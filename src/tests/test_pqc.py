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

import base64
import datetime
import json
import os
from unittest import IsolatedAsyncioTestCase, TestCase

import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID

from src.casdoor.async_main import AsyncCasdoorSDK
from src.casdoor.main import CasdoorSDK

# tokens issued by a local Casdoor with ML-DSA and composite ML-DSA certs, valid until 2036
with open(os.path.join(os.path.dirname(__file__), "pqc_vectors.json"), encoding="utf-8") as f:
    VECTORS = json.load(f)


# the ML-DSA-44 and ML-DSA-65-ES256 tokens must be refused with other keys of the same algorithm
OTHER_CERTIFICATES = [("ML-DSA-44", "otherMlDsa44Certificate"), ("ML-DSA-65-ES256", "otherMlDsa65Es256Certificate")]


def get_sdk(vector, certificate=None):
    return CasdoorSDK(
        endpoint="http://localhost:8000",
        client_id=vector["clientId"],
        client_secret="",
        certificate=certificate or vector["certificate"],
        org_name="built-in",
        application_name="app-built-in",
    )


def get_async_sdk(vector, certificate=None):
    return AsyncCasdoorSDK(
        endpoint="http://localhost:8000",
        client_id=vector["clientId"],
        client_secret="",
        certificate=certificate or vector["certificate"],
        org_name="built-in",
        application_name="app-built-in",
    )


def get_vector(alg):
    return next(v for v in VECTORS["vectors"] if v["alg"] == alg)


class TestPqc(TestCase):
    def test_parse_jwt_token(self):
        self.assertEqual(len(VECTORS["vectors"]), 8)
        for vector in VECTORS["vectors"]:
            with self.subTest(alg=vector["alg"]):
                sdk = get_sdk(vector)
                for name in ["accessToken", "idToken"]:
                    self.assertEqual(jwt.get_unverified_header(vector[name])["alg"], vector["alg"])
                    claims = sdk.parse_jwt_token(vector[name])
                    self.assertEqual(claims["name"], "admin")
                    self.assertIn(vector["clientId"], claims["aud"])

                with self.assertRaises(jwt.InvalidSignatureError):
                    sdk.parse_jwt_token(vector["tampered"])

    def test_other_certificate(self):
        for alg, name in OTHER_CERTIFICATES:
            with self.subTest(alg=alg):
                vector = get_vector(alg)
                sdk = get_sdk(vector, VECTORS[name])
                for token in ["accessToken", "idToken"]:
                    with self.assertRaises(jwt.InvalidSignatureError):
                        sdk.parse_jwt_token(vector[token])

    def test_composite_needs_both_signatures(self):
        # flip a byte of the ML-DSA signature, then of the traditional one
        for alg, ml_dsa_signature_size in [("ML-DSA-65-ES256", 3309), ("ML-DSA-44-Ed25519", 2420)]:
            vector = get_vector(alg)
            sdk = get_sdk(vector)
            header, payload, signature = vector["accessToken"].split(".")
            signature = bytearray(base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4)))
            for i in [10, ml_dsa_signature_size + 10]:
                with self.subTest(alg=alg, i=i):
                    tampered = bytearray(signature)
                    tampered[i] ^= 1
                    encoded = base64.urlsafe_b64encode(bytes(tampered)).rstrip(b"=").decode()
                    with self.assertRaises(jwt.InvalidSignatureError):
                        sdk.parse_jwt_token(f"{header}.{payload}.{encoded}")

    def test_rsa_and_ecdsa(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "casdoor")])
        for alg, key in [
            ("RS256", rsa.generate_private_key(public_exponent=65537, key_size=2048)),
            ("ES256", ec.generate_private_key(ec.SECP256R1())),
        ]:
            with self.subTest(alg=alg):
                cert = (
                    x509.CertificateBuilder()
                    .subject_name(name)
                    .issuer_name(name)
                    .public_key(key.public_key())
                    .serial_number(x509.random_serial_number())
                    .not_valid_before(now)
                    .not_valid_after(now + datetime.timedelta(days=1))
                    .sign(key, hashes.SHA256())
                )
                pem = cert.public_bytes(serialization.Encoding.PEM).decode()
                token = jwt.encode(
                    {"name": "admin", "aud": "client", "exp": now + datetime.timedelta(hours=1)}, key, algorithm=alg
                )
                vector = {"clientId": "client", "certificate": pem}
                self.assertEqual(get_sdk(vector).parse_jwt_token(token)["name"], "admin")
                self.assertEqual(get_async_sdk(vector).parse_jwt_token(token)["name"], "admin")
                with self.assertRaises(jwt.InvalidAudienceError):
                    get_sdk({"clientId": "other", "certificate": pem}).parse_jwt_token(token)

    def test_wrong_algorithm(self):
        # a key of another algorithm, and the algorithms the user allows
        vector = get_vector("ML-DSA-44")
        sdk = get_sdk(vector, get_vector("ML-DSA-44-ES256")["certificate"])
        with self.assertRaises(jwt.InvalidKeyError):
            sdk.parse_jwt_token(vector["accessToken"])

        sdk = get_sdk(vector)
        sdk.algorithms = ["RS256"]
        with self.assertRaises(jwt.InvalidAlgorithmError):
            sdk.parse_jwt_token(vector["accessToken"])

    def test_parse_mcp_identity_token(self):
        # the signature and audience are accepted, the token type is not an MCP identity token
        vector = get_vector("ML-DSA-65-ES384")
        sdk = get_sdk(vector)
        with self.assertRaisesRegex(jwt.InvalidTokenError, "invalid token type"):
            sdk.parse_mcp_identity_token(vector["accessToken"], vector["clientId"])


class TestAsyncPqc(IsolatedAsyncioTestCase):
    async def test_parse_jwt_token(self):
        for vector in VECTORS["vectors"]:
            with self.subTest(alg=vector["alg"]):
                sdk = get_async_sdk(vector)
                for name in ["accessToken", "idToken"]:
                    claims = sdk.parse_jwt_token(vector[name])
                    self.assertEqual(claims["name"], "admin")

                with self.assertRaises(jwt.InvalidSignatureError):
                    sdk.parse_jwt_token(vector["tampered"])

    async def test_other_certificate(self):
        for alg, name in OTHER_CERTIFICATES:
            with self.subTest(alg=alg):
                vector = get_vector(alg)
                sdk = get_async_sdk(vector, VECTORS[name])
                for token in ["accessToken", "idToken"]:
                    with self.assertRaises(jwt.InvalidSignatureError):
                        sdk.parse_jwt_token(vector[token])
