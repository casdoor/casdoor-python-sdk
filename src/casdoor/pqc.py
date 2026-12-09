# Copyright 2026 The Casdoor Authors. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Verifies the JWTs that Casdoor signs with ML-DSA (FIPS 204, RFC 9964) and with the composite ML-DSA
# algorithms (RFC 10073, draft-ietf-jose-pq-composite-sigs). The certificates carry the keys with the
# OIDs of RFC 9881 and RFC 10073, which x509.Certificate.public_key() can't load, so the
# SubjectPublicKeyInfo is read here.

import base64
import hashlib
import json
import re
from typing import Any, Dict, List, Optional

import jwt
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, mldsa
from jwt.algorithms import Algorithm

# name, OID, public key size, signature size, public key class
_ML_DSA = {
    "ML-DSA-44": ("2.16.840.1.101.3.4.3.17", 1312, 2420, mldsa.MLDSA44PublicKey),
    "ML-DSA-65": ("2.16.840.1.101.3.4.3.18", 1952, 3309, mldsa.MLDSA65PublicKey),
    "ML-DSA-87": ("2.16.840.1.101.3.4.3.19", 2592, 4627, mldsa.MLDSA87PublicKey),
}

# name, OID, ML-DSA, traditional algorithm, pre-hash, label
_COMPOSITE = {
    "ML-DSA-44-ES256": ("1.3.6.1.5.5.7.6.40", "ML-DSA-44", "P-256", "sha256", "COMPSIG-MLDSA44-ECDSA-P256-SHA256"),
    "ML-DSA-65-ES256": ("1.3.6.1.5.5.7.6.45", "ML-DSA-65", "P-256", "sha512", "COMPSIG-MLDSA65-ECDSA-P256-SHA512"),
    "ML-DSA-65-ES384": ("1.3.6.1.5.5.7.6.46", "ML-DSA-65", "P-384", "sha512", "COMPSIG-MLDSA65-ECDSA-P384-SHA512"),
    "ML-DSA-87-ES384": ("1.3.6.1.5.5.7.6.49", "ML-DSA-87", "P-384", "sha512", "COMPSIG-MLDSA87-ECDSA-P384-SHA512"),
    "ML-DSA-44-Ed25519": ("1.3.6.1.5.5.7.6.39", "ML-DSA-44", "Ed25519", "sha512", "COMPSIG-MLDSA44-Ed25519-SHA512"),
}

_COMPOSITE_PREFIX = b"CompositeAlgorithmSignatures2025"

# the post-quantum algorithms Casdoor can sign JWT with
PQC_ALGORITHMS: List[str] = list(_ML_DSA) + list(_COMPOSITE)


def _encode_oid(oid: str) -> bytes:
    parts = [int(x) for x in oid.split(".")]
    res = bytearray([parts[0] * 40 + parts[1]])
    for part in parts[2:]:
        chunk = [part & 0x7F]
        part >>= 7
        while part:
            chunk.append(0x80 | (part & 0x7F))
            part >>= 7
        res.extend(reversed(chunk))
    return bytes(res)


_ALGORITHM_BY_OID = {_encode_oid(v[0]): k for k, v in list(_ML_DSA.items()) + list(_COMPOSITE.items())}


def _read_tlv(data: bytes, pos: int):
    """
    Reads the DER element at pos, returns (tag, content start, content end).
    """
    if pos + 2 > len(data):
        raise ValueError("truncated DER")
    tag = data[pos]
    length = data[pos + 1]
    pos += 2
    if length & 0x80:
        n = length & 0x7F
        if n == 0 or n > 4 or pos + n > len(data):
            raise ValueError("invalid DER length")
        length = int.from_bytes(data[pos : pos + n], "big")
        pos += n
    if pos + length > len(data):
        raise ValueError("truncated DER")
    return tag, pos, pos + length


def _get_spki(der: bytes):
    """
    Returns (algorithm OID bytes, public key bytes) of the certificate's SubjectPublicKeyInfo.
    """
    tag, start, _ = _read_tlv(der, 0)
    if tag != 0x30:
        raise ValueError("invalid certificate")
    tag, pos, tbs_end = _read_tlv(der, start)
    if tag != 0x30:
        raise ValueError("invalid certificate")

    # version (optional), serialNumber, signature, issuer, validity, subject, subjectPublicKeyInfo
    tag, _, end = _read_tlv(der, pos)
    if tag == 0xA0:
        pos = end
    for _ in range(5):
        _, _, pos = _read_tlv(der, pos)

    tag, spki_start, _ = _read_tlv(der, pos)
    if tag != 0x30 or pos >= tbs_end:
        raise ValueError("invalid subjectPublicKeyInfo")
    tag, alg_start, alg_end = _read_tlv(der, spki_start)
    if tag != 0x30:
        raise ValueError("invalid subjectPublicKeyInfo")
    tag, oid_start, oid_end = _read_tlv(der, alg_start)
    if tag != 0x06:
        raise ValueError("invalid subjectPublicKeyInfo")
    tag, key_start, key_end = _read_tlv(der, alg_end)
    if tag != 0x03 or key_end == key_start or der[key_start] != 0:
        raise ValueError("invalid subjectPublicKeyInfo")
    return der[oid_start:oid_end], der[key_start + 1 : key_end]


def _pem_to_der(pem: bytes) -> bytes:
    match = re.search(rb"-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----", pem, re.DOTALL)
    if match is None:
        raise ValueError("no certificate found in the PEM")
    return base64.b64decode(b"".join(match.group(1).split()))


class PqcPublicKey:
    """
    An ML-DSA public key, with the traditional public key of a composite algorithm.
    """

    def __init__(self, alg: str, raw: bytes):
        if alg in _ML_DSA:
            ml_dsa_name = alg
        elif alg in _COMPOSITE:
            ml_dsa_name = _COMPOSITE[alg][1]
        else:
            raise jwt.InvalidKeyError(f"unsupported post-quantum algorithm: {alg}")

        _, key_size, _, key_class = _ML_DSA[ml_dsa_name]
        if len(raw) < key_size or (alg in _ML_DSA and len(raw) != key_size):
            raise jwt.InvalidKeyError(f"invalid {alg} public key")

        self.alg = alg
        self.raw = raw
        self.ml_dsa = key_class.from_public_bytes(raw[:key_size])
        self.trad = None
        if alg in _COMPOSITE:
            trad_raw = raw[key_size:]
            trad = _COMPOSITE[alg][2]
            if trad == "Ed25519":
                self.trad = ed25519.Ed25519PublicKey.from_public_bytes(trad_raw)
            else:
                curve = ec.SECP256R1() if trad == "P-256" else ec.SECP384R1()
                self.trad = ec.EllipticCurvePublicKey.from_encoded_point(curve, trad_raw)


def load_certificate_key(certification: bytes) -> Any:
    """
    Returns the public key of the PEM certificate: a PqcPublicKey for the ML-DSA and composite
    algorithms, the key of cryptography otherwise.
    """
    try:
        oid, raw = _get_spki(_pem_to_der(certification))
    except ValueError:
        oid, raw = None, None

    alg = _ALGORITHM_BY_OID.get(oid)
    if alg is not None:
        return PqcPublicKey(alg, raw)

    certificate = x509.load_pem_x509_certificate(certification, default_backend())
    return certificate.public_key()


def _verify_ml_dsa(key, signature: bytes, message: bytes, context: bytes) -> bool:
    try:
        key.verify(signature, message, context)
        return True
    except (InvalidSignature, ValueError):
        return False


class PqcAlgorithm(Algorithm):
    """
    The PyJWT algorithm of an ML-DSA or composite ML-DSA JWS "alg", verification only.
    """

    def __init__(self, alg: str):
        self.alg = alg

    def prepare_key(self, key: Any) -> PqcPublicKey:
        if not isinstance(key, PqcPublicKey) or key.alg != self.alg:
            raise jwt.InvalidKeyError(f"the key is not a {self.alg} public key")
        return key

    def sign(self, msg: bytes, key: Any) -> bytes:
        raise NotImplementedError(f"signing with {self.alg} is not supported")

    def verify(self, msg: bytes, key: PqcPublicKey, sig: bytes) -> bool:
        if self.alg in _ML_DSA:
            return len(sig) == _ML_DSA[self.alg][2] and _verify_ml_dsa(key.ml_dsa, sig, msg, b"")

        _, ml_dsa_name, trad, ph, label = _COMPOSITE[self.alg]
        ml_dsa_signature_size = _ML_DSA[ml_dsa_name][2]
        if len(sig) <= ml_dsa_signature_size:
            return False

        # M' of RFC 10073, with the empty context JOSE requires
        message = _COMPOSITE_PREFIX + label.encode("ascii") + b"\x00" + hashlib.new(ph, msg).digest()
        ml_dsa_ok = _verify_ml_dsa(key.ml_dsa, sig[:ml_dsa_signature_size], message, label.encode("ascii"))

        trad_signature = sig[ml_dsa_signature_size:]
        try:
            if trad == "Ed25519":
                key.trad.verify(trad_signature, message)
            else:
                # the ECDSA signature is DER, not the r || s of ES256
                algorithm = hashes.SHA256() if trad == "P-256" else hashes.SHA384()
                key.trad.verify(trad_signature, message, ec.ECDSA(algorithm))
            trad_ok = True
        except (InvalidSignature, ValueError):
            trad_ok = False

        return ml_dsa_ok and trad_ok

    @staticmethod
    def to_jwk(key_obj: PqcPublicKey, as_dict: bool = False):
        pub = base64.urlsafe_b64encode(key_obj.raw).rstrip(b"=").decode("ascii")
        jwk = {"kty": "AKP", "alg": key_obj.alg, "pub": pub}
        return jwk if as_dict else json.dumps(jwk)

    @staticmethod
    def from_jwk(jwk) -> PqcPublicKey:
        obj: Dict = json.loads(jwk) if isinstance(jwk, str) else jwk
        if obj.get("kty") != "AKP":
            raise jwt.InvalidKeyError("not an AKP key")
        pub = obj.get("pub", "")
        return PqcPublicKey(obj.get("alg", ""), base64.urlsafe_b64decode(pub + "=" * (-len(pub) % 4)))


_pqc_jwt = jwt.PyJWT()
for _alg in PQC_ALGORITHMS:
    _pqc_jwt._jws.register_algorithm(_alg, PqcAlgorithm(_alg))


def decode_jwt(certification: bytes, token: str, algorithms: Optional[List[str]], **kwargs) -> Dict:
    """
    Same as jwt.decode() with the public key of the PEM certificate, and also accepts the
    ML-DSA and composite ML-DSA algorithms if the certificate has such a key.
    """
    key = load_certificate_key(certification)
    if isinstance(key, PqcPublicKey):
        return _pqc_jwt.decode(token, key, algorithms=algorithms, **kwargs)
    return jwt.decode(token, key, algorithms=algorithms, **kwargs)
