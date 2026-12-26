import os
from pathlib import Path

from cryptography.fernet import Fernet
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[2]


def database_url():
    return os.environ["DATABASE_URL"]


def sql_url(url):
    return make_url(url).set(drivername="postgresql+psycopg")


def cipher():
    return Fernet(os.environ["TOKEN_KEY"].encode())
