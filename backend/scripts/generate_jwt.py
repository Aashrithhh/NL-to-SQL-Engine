"""
Generate a HS256 JWT for local testing. Requires: pip install pyjwt.
Usage: python scripts/generate_jwt.py
Set JWT_SECRET in .env to the same secret used here (e.g. "dev-secret").
"""
import jwt
import sys
from datetime import datetime, timedelta

def main():
    secret = "dev-secret"
    payload = {
        "sub": "poc-user",
        "exp": datetime.utcnow() + timedelta(days=365),
        "iat": datetime.utcnow(),
    }
    token = jwt.encode(payload, secret, algorithm="HS256")
    if isinstance(token, bytes):
        token = token.decode("utf-8")
    print(token)
    return 0

if __name__ == "__main__":
    sys.exit(main())
