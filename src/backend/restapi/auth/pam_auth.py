import logging
import pam
from shared import httpErrors

logger = logging.getLogger(__name__)


def auth_user(user, password):
    """Authenticate via PAM, distinguishing an unreachable authentication backend from invalid credentials."""
    if not user or not password:
        return False
    # a separate authenticator per call since its result code is stored on the instance
    authenticator = pam.pam()
    if authenticator.authenticate(user, password):
        return True
    if authenticator.code == pam.PAM_AUTHINFO_UNAVAIL:
        logger.error("PAM authentication service unavailable - %s",
                     authenticator.reason)
        raise httpErrors.AuthProviderUnavailableError()
    logger.error("Login attempt via PAM failed for user '%s' - %s", user,
                 authenticator.reason)
    return False
