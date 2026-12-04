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

import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import TestCase, mock

import requests

from src.casdoor.main import CasdoorSDK


class _SlowHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        time.sleep(2)
        body = b'{"status": "ok", "msg": "", "data": []}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        try:
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:
            pass

    def log_message(self, format, *args):
        pass


def new_sdk(endpoint="http://localhost:8000", **kwargs):
    return CasdoorSDK(
        endpoint=endpoint,
        client_id="client-id",
        client_secret="client-secret",
        certificate="",
        org_name="built-in",
        application_name="app-built-in",
        **kwargs,
    )


class HttpTest(TestCase):
    def test_timeout(self):
        server = HTTPServer(("127.0.0.1", 0), _SlowHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            sdk = new_sdk(f"http://127.0.0.1:{server.server_port}", timeout=0.5)
            start = time.monotonic()
            with self.assertRaises(requests.exceptions.Timeout):
                sdk.get_users()
            self.assertLess(time.monotonic() - start, 1.5)
        finally:
            server.shutdown()
            server.server_close()

    def test_session(self):
        session = requests.Session()
        sdk = new_sdk(session=session, timeout=(3, 7), verify=False)
        user_sdk = sdk.with_access_token("userToken")
        self.assertIs(sdk.session, session)
        self.assertIs(user_sdk.session, session)

        with mock.patch.object(session, "request") as request:
            request.return_value.json.return_value = {"status": "ok", "msg": "", "data": []}
            request.return_value.status_code = 200
            request.return_value.headers = {"content-type": "application/json"}
            request.return_value.text = '{"data": [[true]]}'
            user_sdk.get_users()
            sdk.oauth_token_request(code="code")
            sdk.refresh_token_request("refresh")
            sdk.introspect_token("token")
            sdk.logout("token")
            for call in request.call_args_list:
                self.assertEqual(call.kwargs["timeout"], (3, 7))
                self.assertFalse(call.kwargs["verify"])
            self.assertEqual(request.call_count, 5)
            self.assertEqual(request.call_args_list[0].kwargs["headers"]["Authorization"], "Bearer userToken")

    def test_default_session(self):
        sdk = new_sdk()
        self.assertIsInstance(sdk.session, requests.Session)
        self.assertEqual(sdk.timeout, (10, 60))
        self.assertIsNot(new_sdk().session, sdk.session)
