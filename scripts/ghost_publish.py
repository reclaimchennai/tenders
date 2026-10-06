"""Create or update a blog post on blog.reclaimchennai.city (Ghost 5) from a
post on tenders.reclaimchennai.city/db/blog/<n>.

The Ghost post is a frame around the live one, not a copy of it:

  * a short native introduction (Ghost's own paragraphs), so Ghost's search,
    excerpt, newsletter and RSS all carry real text;
  * the live post in an HTML card, via ?embed=1 (no site header/footer), which
    reports its height so the frame grows to fit. Every figure stays live and
    its numbers follow the archive; a pasted copy would freeze them;
  * the post's share card uploaded as the feature image, and meta/OG/Twitter
    fields set, with canonical_url pointing at the original so search engines
    index one page, not two.

Keys come from ~/.config/tenders/ghost.env (chmod 600, never in the repo):
    GHOST_URL=https://blog.reclaimchennai.city
    GHOST_ADMIN_KEY=<id>:<hex secret>

Idempotent: the post is found by slug and updated in place. New posts are
created as drafts; publishing is a person's decision, made in Ghost admin.

    python scripts/ghost_publish.py --blog 1
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import re
import sys
import time
from pathlib import Path

import requests

ENV = Path.home() / ".config" / "tenders" / "ghost.env"
SITE = "https://tenders.reclaimchennai.city"

POSTS = {
    1: {
        "slug": "anatomy-of-a-tender-scam",
        "title": "Anatomy of a tender scam",
        "tags": ["Investigation", "Tenders", "Bid rigging", "Greater Chennai Corporation"],
        "intro": [
            "One Metrowater road cut in Ward 181 (Kottivakkam, Zone 14), followed from the "
            "trench to the tender to the award, using nothing but the Greater Chennai "
            "Corporation's own bid records on tntenders.gov.in.",
            "Five firms bid on the restoration of Kallathumedu 1st Cross Street. Every one of "
            "them quoted exactly 4.99% below the estimate, to the paisa, and every one was "
            "ranked L1. Across the city, identical bids turn up in the Corporation's tenders "
            "several times as often as in any other large department, and they pile up at "
            "exactly the two lines where, by an official's own account, a firm would owe an "
            "extra deposit.",
            "The full investigation is below: interactive, with a ward map, the bid records "
            "street by street, and every figure linked to the tenders it came from. The "
            "numbers update as the archive grows.",
        ],
    },
}


def env() -> dict:
    out = {}
    for line in ENV.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def admin_token(key: str) -> str:
    """Ghost Admin API JWT (HS256, five minutes), signed with the hex secret."""
    kid, secret = key.split(":")
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()  # noqa: E731
    iat = int(time.time())
    head = b64(json.dumps({"alg": "HS256", "kid": kid, "typ": "JWT"}, separators=(",", ":")).encode())
    body = b64(json.dumps({"iat": iat, "exp": iat + 300, "aud": "/admin/"}, separators=(",", ":")).encode())
    sig = hmac.new(bytes.fromhex(secret), f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{b64(sig)}"


class Ghost:
    def __init__(self, url: str, key: str):
        self.api = url.rstrip("/") + "/ghost/api/admin"
        self.key = key

    def _h(self) -> dict:
        return {"Authorization": f"Ghost {admin_token(self.key)}", "Accept-Version": "v5.0"}

    def get(self, path, **params):
        r = requests.get(self.api + path, headers=self._h(), params=params, timeout=60)
        r.raise_for_status()
        return r.json()

    def send(self, method, path, payload, **params):
        r = requests.request(method, self.api + path, headers=self._h(), params=params,
                             json=payload, timeout=60)
        if r.status_code >= 400:
            sys.exit(f"Ghost {method} {path}: {r.status_code} {r.text[:600]}")
        return r.json()

    def upload_image(self, png: bytes, name: str) -> str:
        r = requests.post(self.api + "/images/upload/", headers=self._h(), timeout=120,
                          files={"file": (name, png, "image/png")}, data={"purpose": "image"})
        r.raise_for_status()
        return r.json()["images"][0]["url"]


def page_meta(n: int) -> dict:
    """The live post's own title, description and share card, so Ghost carries
    exactly what the original says about itself."""
    h = requests.get(f"{SITE}/db/blog/{n}", timeout=300).text

    def meta(prop):
        m = re.search(rf'<meta (?:property|name)="{re.escape(prop)}" content="([^"]*)"', h)
        return m.group(1).replace("&#39;", "'").replace("&amp;", "&") if m else ""
    return {"og_title": meta("og:title"), "description": meta("og:description"),
            "image": meta("og:image"), "alt": meta("og:image:alt")}


def theme_part(which: str) -> str:
    t = (Path(__file__).resolve().parents[1] / "deploy" / "ghost-theme.html").read_text()
    return t.split(f"<!-- {which}-START -->", 1)[1].split(f"<!-- {which}-END -->", 1)[0].strip()


def html_body(n: int, intro: list[str]) -> str:
    embed = (Path(__file__).resolve().parents[1] / "deploy" / "ghost-embed.html").read_text()
    embed = re.sub(r"<!--.*?-->", "", embed, flags=re.S).strip()
    embed = embed.replace("/db/blog/1?embed=1", f"/db/blog/{n}?embed=1").replace(
        "tenders-blog-1", f"tenders-blog-{n}")
    paras = "".join(f"<p>{p}</p>" for p in intro)
    # kg-card markers keep the embed as one HTML card through Ghost's
    # HTML-to-Lexical conversion instead of having its script stripped.
    return (paras + "<!--kg-card-begin: html-->" + embed + "<!--kg-card-end: html-->" +
            f'<p><em>Read it on its own page: <a href="{SITE}/db/blog/{n}">{SITE}/db/blog/{n}</a>. '
            f'Every figure comes from the bid records preserved at '
            f'<a href="{SITE}">tenders.reclaimchennai.city</a>; the full analysis by department '
            f'and year is at <a href="{SITE}/db">/db</a>.</em></p>')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--blog", type=int, default=1)
    ap.add_argument("--publish", action="store_true",
                    help="publish instead of leaving as a draft (normally done in Ghost admin)")
    a = ap.parse_args()
    cfg, spec = env(), POSTS[a.blog]
    g = Ghost(cfg["GHOST_URL"], cfg["GHOST_ADMIN_KEY"])
    meta = page_meta(a.blog)

    png = requests.get(meta["image"], timeout=120).content
    feature = g.upload_image(png, f"tenders-blog-{a.blog}.png")

    fields = {
        "title": spec["title"], "slug": spec["slug"],
        "html": html_body(a.blog, spec["intro"]),
        "custom_excerpt": meta["description"][:300],
        "feature_image": feature, "feature_image_alt": meta["alt"][:190],
        "feature_image_caption": "From the bid records preserved at tenders.reclaimchennai.city",
        "meta_title": meta["og_title"][:300], "meta_description": meta["description"][:500],
        "og_title": meta["og_title"][:300], "og_description": meta["description"][:500], "og_image": feature,
        "twitter_title": meta["og_title"][:300], "twitter_description": meta["description"][:500],
        "twitter_image": feature,
        "canonical_url": f"{SITE}/db/blog/{a.blog}",
        # Light and dark for this post even before the site-wide code
        # injection is installed (deploy/ghost-theme.html explains both).
        "codeinjection_head": theme_part("HEAD"),
        "codeinjection_foot": theme_part("FOOT"),
        "tags": [{"name": t} for t in spec["tags"]],
    }
    found = g.get("/posts/", filter=f"slug:{spec['slug']}", formats="html").get("posts", [])
    if found:
        post = found[0]
        fields["updated_at"] = post["updated_at"]
        if a.publish:
            fields["status"] = "published"
        out = g.send("PUT", f"/posts/{post['id']}/", {"posts": [fields]}, source="html")
    else:
        fields["status"] = "published" if a.publish else "draft"
        out = g.send("POST", "/posts/", {"posts": [fields]}, source="html")
    p = out["posts"][0]
    print(json.dumps({"id": p["id"], "status": p["status"], "url": p["url"], "slug": p["slug"],
                      "edit": cfg["GHOST_URL"].rstrip("/") + f"/ghost/#/editor/post/{p['id']}"}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
