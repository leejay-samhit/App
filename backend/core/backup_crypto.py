"""Password-locked backup files (AES-256-GCM, scrypt key).

File layout
    MAGIC (8 bytes) | header length (4, big-endian) | header JSON
    then segments:  ciphertext length (4) | ciphertext (+16-byte tag)

Every segment is sealed with nonce = prefix(8) + counter(4) and with the header
bytes, the counter and a final-segment flag as associated data, so a file that
is edited, reordered, cut short or given a forged header fails to open. The
password is never stored anywhere — forget it and the file is unreadable.
"""
import base64
import json
import os
import struct
from typing import Iterable, Iterator, Tuple

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIC = b"SLCBAK1\n"
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 1
MIN_PASSWORD = 8
MAX_SEGMENT = 64 * 1024 * 1024


class WrongPassword(Exception):
    pass


class BadFile(Exception):
    pass


def check_password(pw: str) -> str:
    if not isinstance(pw, str) or len(pw) < MIN_PASSWORD:
        raise ValueError(f"Backup password must be at least {MIN_PASSWORD} characters")
    if len(pw) > 256:
        raise ValueError("Backup password is too long")
    return pw


def _key(pw: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(pw.encode("utf-8"))


def _aad(header: bytes, counter: int, final: bool) -> bytes:
    return header + struct.pack(">IB", counter, 1 if final else 0)


class Sealer:
    """Encrypts a backup as it is packed, one segment per call."""

    def __init__(self, password: str, meta: dict):
        salt, self._prefix = os.urandom(16), os.urandom(8)
        self.header = json.dumps({
            **meta, "cipher": "AES-256-GCM", "kdf": "scrypt",
            "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P,
            "salt": base64.b64encode(salt).decode(), "nonce_prefix": base64.b64encode(self._prefix).decode(),
        }, sort_keys=True).encode()
        self._aes = AESGCM(_key(check_password(password), salt, SCRYPT_N, SCRYPT_R, SCRYPT_P))
        self._n = 0

    def preamble(self) -> bytes:
        return MAGIC + struct.pack(">I", len(self.header)) + self.header

    def seal(self, plain: bytes, final: bool) -> bytes:
        ct = self._aes.encrypt(self._prefix + struct.pack(">I", self._n), plain, _aad(self.header, self._n, final))
        self._n += 1
        return struct.pack(">I", len(ct)) + ct


class _Reader:
    def __init__(self, chunks: Iterable[bytes]):
        self._it, self._buf = iter(chunks), bytearray()

    def take(self, n: int) -> bytes:
        while len(self._buf) < n:
            try:
                self._buf.extend(next(self._it))
            except StopIteration:
                raise BadFile("The file is cut short or damaged")
        out = bytes(self._buf[:n]); del self._buf[:n]
        return out

    def at_end(self) -> bool:
        while not self._buf:
            try:
                self._buf.extend(next(self._it))
            except StopIteration:
                return True
        return False


def read_header(first: bytes) -> dict:
    if not first.startswith(MAGIC):
        raise BadFile("This is not a password-locked Slangcart backup. Only locked backups can be restored.")
    (hl,) = struct.unpack(">I", first[8:12])
    try:
        return json.loads(first[12:12 + hl])
    except Exception:
        raise BadFile("The file header is damaged")


def open_stream(chunks: Iterable[bytes], password: str) -> Tuple[dict, Iterator[bytes]]:
    """Returns (header, plaintext iterator). Raises WrongPassword on the first
    segment if the password is wrong, BadFile on any tampering/truncation."""
    rd = _Reader(chunks)
    if rd.take(8) != MAGIC:
        raise BadFile("This is not a password-locked Slangcart backup. Only locked backups can be restored.")
    (hl,) = struct.unpack(">I", rd.take(4))
    if hl > 65536:
        raise BadFile("The file header is damaged")
    header_bytes = rd.take(hl)
    try:
        h = json.loads(header_bytes)
        aes = AESGCM(_key(password, base64.b64decode(h["salt"]), int(h["n"]), int(h["r"]), int(h["p"])))
        prefix = base64.b64decode(h["nonce_prefix"])
    except Exception:
        raise BadFile("The file header is damaged")

    def _segment(n: int) -> Tuple[bytes, bool]:
        (ln,) = struct.unpack(">I", rd.take(4))
        if ln > MAX_SEGMENT:
            raise BadFile("The file is damaged")
        ct = rd.take(ln)
        nonce = prefix + struct.pack(">I", n)
        last = rd.at_end()
        try:
            return aes.decrypt(nonce, ct, _aad(header_bytes, n, last)), last
        except InvalidTag:
            try:                       # right key, wrong final flag = cut short / extended
                aes.decrypt(nonce, ct, _aad(header_bytes, n, not last))
            except InvalidTag:
                if n == 0:
                    raise WrongPassword("Wrong backup password")
            raise BadFile("The file is cut short or damaged")

    first, last = _segment(0)      # fail fast on a wrong password

    def _gen() -> Iterator[bytes]:
        yield first
        n, done = 1, last
        while not done:
            plain, done = _segment(n)
            n += 1
            yield plain
    return h, _gen()
