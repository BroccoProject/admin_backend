import bcrypt


def hash_password(password: str) -> str:
    # bcrypt only looks at the first 72 bytes, and newer versions raise an error beyond that.
    return bcrypt.hashpw(password.encode()[:72], bcrypt.gensalt()).decode()


def check_password(password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(password.encode()[:72], password_hash.encode())
