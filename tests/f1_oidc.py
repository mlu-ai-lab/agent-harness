"""Loopback authorization-code flow for the browser fixture, reusing FakeOIDC JWTs."""

import json
from html import escape
from secrets import token_urlsafe
from urllib.parse import parse_qs, urlencode, urlsplit


class BrowserOIDC:
    def __init__(self, issuer, web_origin):
        self.issuer = issuer
        self.web_origin = web_origin
        self.codes = {}

    def discovery(self):
        base = self.issuer.issuer
        return {
            "authorization_endpoint": base + "/authorize",
            "token_endpoint": base + "/token",
            "response_types_supported": ["code"],
            "subject_types_supported": ["public"],
            "id_token_signing_alg_values_supported": ["RS256"],
            "token_endpoint_auth_methods_supported": [
                "client_secret_basic",
                "client_secret_post",
            ],
            "code_challenge_methods_supported": ["S256"],
            "scopes_supported": ["openid", "profile", "email"],
        }

    def authorize(self, handler):
        params = parse_qs(urlsplit(handler.path).query)
        if params.get("client_id") != [self.issuer.audience] or not params.get(
            "redirect_uri", [""]
        )[0].startswith(self.web_origin + "/"):
            handler.send_error(400)
            return
        if "tenant" not in params:
            fields = "".join(
                f'<input type="hidden" name="{escape(key)}" value="{escape(values[0])}">'
                for key, values in params.items()
            )
            body = f"""<form method="get">{fields}
<label>Tenant <select name="tenant"><option>acme</option><option>other</option></select></label>
<label><input type="checkbox" name="expired" value="1">Expired token</label>
<button>Continue</button></form>"""
            self.send(handler, body.encode(), "text/html")
            return
        tenant = params["tenant"][0]
        if tenant not in {"acme", "other"}:
            handler.send_error(400)
            return
        claims = {
            "name": "Alice Fixture",
            "email": f"alice@{tenant}.example",
            "email_verified": True,
        }
        if nonce := params.get("nonce"):
            claims["nonce"] = nonce[0]
        code = token_urlsafe()
        self.codes[code] = self.issuer.token(
            "alice",
            tenant,
            expires_in=-600 if "expired" in params else 300,
            claims=claims,
        )
        query = {"code": code}
        if state := params.get("state"):
            query["state"] = state[0]
        handler.send_response(302)
        handler.send_header(
            "Location", params["redirect_uri"][0] + "?" + urlencode(query)
        )
        handler.end_headers()

    def token(self, handler):
        fields = parse_qs(
            handler.rfile.read(int(handler.headers["Content-Length"])).decode()
        )
        token = self.codes.pop(fields.get("code", [""])[0], None)
        if token is None:
            handler.send_error(400)
            return
        body = {
            "id_token": token,
            "access_token": token,
            "token_type": "Bearer",
            "expires_in": 300,
        }
        self.send(handler, json.dumps(body).encode(), "application/json")

    @staticmethod
    def send(handler, body, content_type):
        handler.send_response(200)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
