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

from typing import List, Optional

import jwt
from cryptography import x509
from cryptography.hazmat.backends import default_backend


class ActClaim:
    def __init__(self):
        self.sub = ""
        self.client_id = ""
        self.agent = ""
        self.act = None

    @classmethod
    def from_dict(cls, data: dict) -> Optional["ActClaim"]:
        if not isinstance(data, dict):
            return None

        act = cls()
        for key, value in data.items():
            if key == "act":
                act.act = cls.from_dict(value)
            elif hasattr(act, key):
                setattr(act, key, value)
        return act

    def __str__(self):
        return str(self.to_dict())

    def to_dict(self) -> dict:
        res = dict(self.__dict__)
        if self.act is not None:
            res["act"] = self.act.to_dict()
        return res


class McpIdentityClaims:
    def __init__(self):
        self.iss = ""
        self.sub = ""
        self.aud: List[str] = []
        self.iat = 0
        self.nbf = 0
        self.exp = 0
        self.jti = ""
        self.tokenType = ""
        self.mcp_server = ""
        self.trace_id = ""
        self.tool = ""
        self.azp = ""
        self.agent = ""
        self.act: Optional[ActClaim] = None
        self.owner = ""
        self.name = ""
        self.preferred_username = ""
        self.displayName = ""
        self.email = ""
        self.groups: List[str] = []
        self.roles: List[str] = []

    @classmethod
    def from_dict(cls, data: dict) -> Optional["McpIdentityClaims"]:
        if data is None:
            return None

        claims = cls()
        for key, value in data.items():
            if key == "act":
                claims.act = ActClaim.from_dict(value)
            elif key == "aud" and isinstance(value, str):
                claims.aud = [value]
            elif hasattr(claims, key):
                setattr(claims, key, value)
        return claims

    def __str__(self):
        return str(self.to_dict())

    def to_dict(self) -> dict:
        res = dict(self.__dict__)
        if self.act is not None:
            res["act"] = self.act.to_dict()
        return res


def parse_mcp_identity_token(
    certification: bytes, algorithms: List[str], token: str, audience: Optional[str] = None
) -> McpIdentityClaims:
    token = token.strip()
    if token[:7].lower() == "bearer ":
        token = token[7:].strip()

    certificate = x509.load_pem_x509_certificate(certification, default_backend())
    options = {"require": ["exp"]}
    if not audience:
        options["verify_aud"] = False

    data = jwt.decode(
        token,
        certificate.public_key(),
        algorithms=algorithms,
        audience=audience or None,
        options=options,
    )
    if data.get("tokenType") != "mcp-identity":
        raise jwt.InvalidTokenError(f"invalid token type: {data.get('tokenType')}, expected: mcp-identity")

    return McpIdentityClaims.from_dict(data)
