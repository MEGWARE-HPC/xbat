import re
from authlib.integrations.flask_oauth2 import AuthorizationServer
from authlib.oauth2.rfc6749 import grants
from authlib.oauth2.rfc7009 import RevocationEndpoint
from flask import request, current_app as app
from shared import httpErrors
from shared.mongodb import MongoDB
from shared.helpers import get_entry_string
from shared.date import get_current_datetime
from backend.restapi.auth.ipa import IPAConnection
from backend.restapi.auth.ldap import LDAPConnection
from backend.restapi.auth import pam_auth
from backend.restapi.auth.models import Client, Token, User
from backend.restapi.grpc_client import XbatCtldRpcClient
from backend.restapi.valkey import Valkey

AUTHENTICATION_PROVIDER = app.config["CONFIG"]["authentication"]["provider"]

ipa = IPAConnection()
ldap = LDAPConnection()
db = MongoDB()
rpcClient = XbatCtldRpcClient()
valkey = Valkey()

MAX_FAILED_LOGINS = 10
FAILED_LOGIN_WINDOW = 15 * 60  # seconds


def _failed_login_key(username):
    address = request.headers.get("X-Real-IP") or request.remote_addr or ""
    return f"failed-logins:{address}:{username}"


def login_throttled(username):
    """Checks whether too many failed logins were recorded recently."""
    count = valkey.get_counter(_failed_login_key(username))
    return count is not None and count >= MAX_FAILED_LOGINS


def record_failed_login(username):
    valkey.increment(_failed_login_key(username), FAILED_LOGIN_WINDOW)

DAEMON_CLIENT_ID = "xbatd"
VALID_USERNAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.@-]{0,63}$")
# get_tokeninfo runs in the connexion security middleware, which is outside of the
# flask application context, keep a reference to the app to push the context there
FLASK_APP = app._get_current_object()


def get_user_scopes(user):
    """Scopes are always derived from the current role of the user."""
    return list(app.config["security_roles"].get(user.user_type, []))


def get_tokeninfo(access_token):
    """
    Get allowed scopes for token within the flask application context.
    Returns None is invalid, revoked or expired, which triggers an OAuthResponseProblem

    :param access_token: access token.
    :return: dictionary with scopes and client id or None
    """
    with FLASK_APP.app_context():
        return _get_tokeninfo(access_token)


def _get_tokeninfo(access_token):
    token = Token.load_token(access_token=access_token)
    if not token or not token.is_access_token_active():
        return None

    scopes = token.scope

    if token.user_id:
        user = User.load_user_by_id(token.user_id)
        if user is None or not user.is_active():
            return None
        scopes = get_user_scopes(user)
    elif token.client_id != DAEMON_CLIENT_ID:
        return None

    return {"scopes": scopes, "client_id": token.client_id}


class CustomRevocationEndpoint(RevocationEndpoint):
    """Token revocation endpoint"""
    CLIENT_AUTH_METHODS = ["none", "client_secret_basic"]

    def query_token(self, token, token_type_hint):
        if token_type_hint == "access_token":
            return Token.load_token(access_token=token)
        else:
            return Token.load_token(refresh_token=token)

    def revoke_token(self, token, request):
        token.revoke()


class PasswordGrant(grants.ResourceOwnerPasswordCredentialsGrant):
    """Password grant for token endpoint"""
    # TODO Check why password grant does not support token_endpoint_auth_method "none" by default
    # TODO Check if PKCE is required
    TOKEN_ENDPOINT_AUTH_METHODS = ["none", "client_secret_basic"]

    def authenticate_user(self, username, password):
        user = User.load_user(username)
        if user is not None and user.is_active() and user.check_password(
                password):
            user.last_login = get_current_datetime()
            user.update("last_login")
            return user
        record_failed_login(str(username)[:64])
        raise httpErrors.OAuthLoginGrantError()


def with_demo_hint(error):
    """In demo mode only internal accounts can log in, point users to the demo account."""
    if app.config["DEMO_MODE"]:
        demo_user = app.config["CONFIG"]["demo"].get("user", "demo")
        error.description = f"{error.description.rstrip('.')}. This is a demo instance, please log in with the demo account '{demo_user}'."
    return error


def authenticate_external(username, password):
    """
    Authenticate user against the configured external authentication provider.

    :return: user information or None if authentication failed
    :raises AuthProviderUnavailableError: if the provider cannot be reached
    """
    if AUTHENTICATION_PROVIDER == "ipa":
        info = ipa.get_user(user=username, password=password)
        if info is not None:
            return info["result"]
        app.logger.error("Authentication against IPA failed for user '%s'",
                         username)

    elif AUTHENTICATION_PROVIDER == "ldap":
        if ldap.auth_user(user=username, password=password):
            # ldap does not provide user details
            return rpcClient.get_user_info(username)
        app.logger.error("Authentication against LDAP failed for user '%s'",
                         username)

    elif AUTHENTICATION_PROVIDER == "pam":
        if pam_auth.auth_user(username, password):
            return rpcClient.get_user_info(username)
        app.logger.error("Authentication against PAM failed for user '%s'",
                         username)

    return None


def validate_client(client_id):
    """
    Validates user based on blacklist/whitelist and credentials with external authorization provider.

    Will insert and update users and register client if not present.
    """

    form = request.form.to_dict()
    grant_type = form.get("grant_type")

    # the daemon client must only be used with its own credentials
    if client_id == DAEMON_CLIENT_ID:
        if grant_type != "client_credentials":
            raise httpErrors.OAuthLoginError()
        return True

    if grant_type != "password":
        raise httpErrors.OAuthLoginError()

    username = form.get("username") or ""
    password = form.get("password") or ""

    if not VALID_USERNAME.match(username) or not len(password):
        raise httpErrors.OAuthLoginError()

    # users may only request tokens for their own clients
    if client_id not in (f"wf_{username}", username):
        raise httpErrors.OAuthLoginError()

    if login_throttled(username):
        app.logger.warning("Too many failed logins for user '%s'", username)
        raise httpErrors.OAuthLoginError(
            "Too many failed login attempts. Please try again later.")

    user = User.load_user(username)

    # admin and demo are already checked by query_client
    # and must not be imported by external authentication system
    # since they are internal accounts
    if user is not None and (user.user_type == "admin" or
                             (app.config["DEMO_MODE"]
                              and user.user_type == "demo")):
        return True

    # user found but blocked
    if user is not None and not user.is_active():
        app.logger.warning("Blocked user '%s' login request", username)
        raise httpErrors.OAuthLoginError(
            f"User '{username}' blocked from login due to inactive account")

    try:
        user_info = authenticate_external(username, password)
    except httpErrors.AuthProviderUnavailableError as e:
        # an unreachable provider must not count as failed login
        raise with_demo_hint(e)

    # TODO raise proper error according to reason (invalid password, blocked etc.)
    if user_info is None or not bool(user_info) or not (
            "uidnumber" in user_info
    ) or not ("gidnumber" in user_info) or not ("homedirectory" in user_info):
        record_failed_login(username)
        raise with_demo_hint(httpErrors.OAuthLoginError())

    uid = get_entry_string(user_info["uidnumber"])
    gid = get_entry_string(user_info["gidnumber"])
    homedirectory = get_entry_string(user_info["homedirectory"])

    if user is None:
        # Some authentication providers check the username in a case-insensitive way.
        # This may lead to multiple users with the same UID but different usernames e.g. "user", "User", "uSer".
        # Therefore we need to check if the UID already exists in the database.
        # Warning: this does not account for UID changes in the external authentication system.
        user_by_uid = User.load_user_by_uid(uid)

        if user_by_uid is None:
            user = User(user_name=username,
                        password="",
                        user_type="user",
                        uidnumber=uid,
                        gidnumber=gid,
                        homedirectory=homedirectory)
            if not user.is_active():
                app.logger.warning("Rejected login request of user '%s'",
                                   username)
                raise httpErrors.OAuthLoginError()
            if user.insert() is None:
                app.logger.error("Could not create new user '%s' in database",
                                 username)
                raise httpErrors.InternalServerError()
        else:
            app.logger.error("User '%s' already exists with UID '%s' as '%s'",
                             username, uid, user_by_uid.user_name)
            raise httpErrors.OAuthLoginError(
                "A user with this UID already exists but under a different username. Please log in using the exact same username as your first login. If you're unsure, contact your system administrator."
            )
    else:
        # identity may have changed in the external authentication system
        if str(user.uidnumber) != str(uid):
            user_by_uid = User.load_user_by_uid(uid)
            if user_by_uid is not None and user_by_uid.user_name != user.user_name:
                app.logger.error(
                    "UID '%s' of user '%s' is already assigned to '%s'", uid,
                    username, user_by_uid.user_name)
                raise httpErrors.OAuthLoginError()
        user.uidnumber = uid
        user.gidnumber = gid
        user.homedirectory = homedirectory
        if not user.update("uidnumber", "gidnumber", "homedirectory"):
            app.logger.error("Could not update user '%s' in database",
                             username)
            raise httpErrors.InternalServerError()

    # create separate clients for frontend and swagger
    client_ids = [f"wf_{username}", username]

    for client_id in client_ids:
        client = Client.load_client(client_id)
        if client is None:
            app.logger.debug("Registering client '%s' for user '%s'",
                             client_id, user.user_name)
            client = Client(client_id=client_id,
                            name=user.user_name,
                            default_scopes=" ".join(get_user_scopes(user)))

            if client.insert() is None:
                app.logger.error(
                    "Could not register client '%s' for user '%s'", client_id,
                    user.user_name)
                raise httpErrors.InternalServerError()

    return True


def query_client(client_id):
    """
    Returns matching client for client_id after validation with external authorization provider.
    
    :param client_id: client identifier
    :return: Client
    """

    # perform validation only on token endpoint as query_client is also called on revocation
    # TODO check with /oauth/authorize
    if request.path == "/oauth/token" and not validate_client(client_id):
        return None
    return Client.load_client(client_id)


def save_token(token_data, request):
    """
    Store new token in database.
    
    :param token_data: token information
    :param request: client request
    """

    if request.user is None and request.client is None: return

    if request.user:
        scope = " ".join(get_user_scopes(request.user))
    elif request.client.client_id == DAEMON_CLIENT_ID:
        scope = request.client.default_scopes
    else:
        return

    Token(client_id=request.client.client_id,
          user_id=request.user.get_user_id() if request.user else None,
          **{
              **token_data, "scope": scope
          }).insert()


app.config['OAUTH2_TOKEN_EXPIRES_IN'] = {
    'implicit': 3600,  # 1 hour
    'password': 86400,  # 1 day
    'client_credentials': 900,  # 15 minutes
    'refresh_token': 604800  # 1 week
}

authorization = AuthorizationServer(query_client=query_client,
                                    save_token=save_token)


def config_oauth(app):
    """
    Initializes and configures the OAuth authorization.

    Refresh token and introspection endpoint not supported. Token scope validation
    performed by connexion.
    
    :param app: flask application
    """

    authorization.init_app(app)

    # general authentication
    authorization.register_grant(PasswordGrant)
    # for swagger UI
    authorization.register_grant(grants.ImplicitGrant)
    # for xbatd
    authorization.register_grant(grants.ClientCredentialsGrant)

    authorization.register_endpoint(CustomRevocationEndpoint)
