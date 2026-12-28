"""Minimal Bluesky client: log in, post, label the account as a bot."""
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone


class LoginError(Exception):
    """Bad handle or app password: retrying will not help."""


class Bluesky:
    def __init__(self, handle, password, host=None):
        self.host = host or os.environ.get("BLUESKY_HOST", "https://bsky.social")
        self.token = None
        self.born = time.monotonic()
        try:
            s = self._call("com.atproto.server.createSession", {"identifier": handle, "password": password})
        except RuntimeError as e:
            if " 400:" in str(e) or " 401:" in str(e):
                raise LoginError(str(e)) from None
            raise
        self.token, self.did = s["accessJwt"], s["did"]
        # Safety net if saved state is ever lost: never repeat a recent post.
        got = self._call(f"com.atproto.repo.listRecords?repo={self.did}&collection=app.bsky.feed.post&limit=100")
        self.recent = {r["value"].get("text") for r in got.get("records", [])}

    def _call(self, method, body=None, mime="application/json"):
        head = {"Content-Type": mime}
        if self.token:
            head["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(f"{self.host}/xrpc/{method}", headers=head,
                                     data=body if isinstance(body, bytes) else
                                     json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Bluesky {method.split('?')[0]} {e.code}: {e.read().decode()[:300]}") from None

    @property
    def stale(self):
        return time.monotonic() - self.born > 3600      # access tokens are short-lived

    def post(self, text, image=None, alt=""):
        """image: (jpeg bytes, width, height). Returns False if this exact text is already on the account."""
        if text in self.recent:
            return False
        rec = {"$type": "app.bsky.feed.post", "text": text, "langs": ["en"],
               "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
        if image:
            data, w, h = image
            try:
                blob = self._call("com.atproto.repo.uploadBlob", data, "image/jpeg")["blob"]
                rec["embed"] = {"$type": "app.bsky.embed.images", "images": [
                    {"image": blob, "alt": alt[:1900], "aspectRatio": {"width": w, "height": h}}]}
            except Exception as e:           # the report matters more than the picture
                print(f"::warning::image upload failed, posting text only: {e}", flush=True)
        self._call("com.atproto.repo.createRecord",
                   {"repo": self.did, "collection": "app.bsky.feed.post", "record": rec})
        self.recent.add(text)
        return True

    def label_as_bot(self):
        """Add the 'bot' self-label, keeping everything else on the profile."""
        base = {"repo": self.did, "collection": "app.bsky.actor.profile", "rkey": "self"}
        try:
            got = self._call(f"com.atproto.repo.getRecord?repo={self.did}&collection=app.bsky.actor.profile&rkey=self")
            prof, extra = got["value"], {"swapRecord": got["cid"]}
        except RuntimeError as e:
            if "RecordNotFound" not in str(e):
                raise
            prof, extra = {"$type": "app.bsky.actor.profile"}, {}
        vals = prof.get("labels", {}).get("values", [])
        if any(v.get("val") == "bot" for v in vals):
            return False
        prof["labels"] = {"$type": "com.atproto.label.defs#selfLabels", "values": vals + [{"val": "bot"}]}
        self._call("com.atproto.repo.putRecord", {**base, "record": prof, **extra})
        return True
