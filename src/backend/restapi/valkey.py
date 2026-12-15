import logging
import os
import redis
import pickle
import hmac
import hashlib
from flask import current_app as app
from shared.helpers import format_error
from shared.configuration import get_logger

logger = logging.getLogger(get_logger())

EXPIRE_TIME = 60 * 60 * 24 * 7  # one week (seconds)
SIGNATURE_LENGTH = 32


class Valkey():
    connection_pool = None
    conninfo = ""
    pool_name = ""
    pool_instance = 0
    signing_key = None

    def __init__(self):
        pass

    def connect(self):
        with app.app_context():
            if not "valkey" in app.config["CONFIG"]:
                logger.error(
                    "Invalid xbat.conf. Missing valkey configuration.")
                return False
            config = app.config["CONFIG"]["valkey"]
            self.conninfo = f'redis://{config["host"]}:{config["port"]}/{config["database"]}'
        try:
            self.pool_name = f"redis-pool-{os.getpid()}-{self.pool_instance}"
            self.pool_instance += 1
            logger.debug("Creating %s", self.pool_name)
            # decode_responses=True (handled by pickle)
            # TODO use async connection pool
            # https://redis-py.readthedocs.io/en/stable/connections.html#connectionpool-async
            self.connection_pool = redis.ConnectionPool.from_url(
                self.conninfo, socket_timeout=0.5)
            return True
        except (redis.exceptions.ConnectionError) as e:
            app.logger.error(format_error(e))
            self.connection_pool = None
        return False

    def disconnect(self):
        if self.connection_pool is not None:
            self.connection_pool.close()

    def _get_signing_key(self):
        # derived from a secret only known to xbat services
        if self.signing_key is None:
            with app.app_context():
                secret = app.config["CONFIG"]["mongodb"]["password"]
            self.signing_key = hashlib.sha256(
                ("xbat-cache:" + secret).encode()).digest()
        return self.signing_key

    def _sign(self, payload):
        signature = hmac.new(self._get_signing_key(), payload,
                             hashlib.sha256).digest()
        return signature + payload

    def _verify(self, data):
        """Returns payload if it was stored by xbat, otherwise None. Entries are only deserialized after verification."""
        if data is None or len(data) <= SIGNATURE_LENGTH:
            return None
        signature, payload = data[:SIGNATURE_LENGTH], data[SIGNATURE_LENGTH:]
        expected = hmac.new(self._get_signing_key(), payload,
                            hashlib.sha256).digest()
        if not hmac.compare_digest(signature, expected):
            return None
        return payload

    def _execute(self, operation, key, value=None):
        if self.connection_pool is None:
            if not self.connect():
                return None

        result = None

        try:
            logger.debug(
                f"[valkey {operation}] {key} on pool {self.pool_name}")
            with redis.Redis(connection_pool=self.connection_pool) as client:
                if operation == "get":
                    result = self._verify(client.get(key))
                    if result is not None:
                        result = pickle.loads(result)
                elif operation == "set":
                    result = client.set(key,
                                        self._sign(pickle.dumps(value)),
                                        ex=EXPIRE_TIME)

        except (redis.exceptions.RedisError) as e:
            logger.error("Error calling valkey.\n %s", format_error(e))

        return result

    def _counter(self, operation, key, expire=None):
        if self.connection_pool is None:
            if not self.connect():
                return None
        try:
            with redis.Redis(connection_pool=self.connection_pool) as client:
                if operation == "increment":
                    value = client.incr(key)
                    if value == 1 and expire:
                        client.expire(key, expire)
                    return value
                value = client.get(key)
                return int(value) if value is not None else 0
        except (redis.exceptions.RedisError, ValueError) as e:
            logger.error("Error calling valkey.\n %s", format_error(e))
        return None

    def increment(self, key, expire):
        """Increments counter which expires after the specified time (seconds)."""
        return self._counter("increment", key, expire)

    def get_counter(self, key):
        return self._counter("get", key)

    def get(self, key):
        return self._execute("get", key)

    def set(self, key, value):
        return self._execute("set", key, value)
