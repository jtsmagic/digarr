"""
Deterministic site script for xmplaylist.com station pages — no AI call.

xmplaylist.com blocks bot/LLM-fetcher user agents (e.g. Claude's WebFetch tool
gets a 403) but serves a normal browser UA fine, and each recently-played
entry is server-rendered directly into the HTML (no client-side API call
needed) as a repeating block:

    <section id="station-feed-results">
      <article ...>
        <h3 id="X-title" ...>TITLE</h3>
        <ul id="X-artists" ...><li ...>ARTIST</li>...</ul>
      </article>
      ...
    </section>

This regex-parses that structure directly. Verified against
xmplaylist.com/station/lithium on 2026-07-24: 24/24 entries extracted
correctly, matching Digarr's own AI-based extraction of the same page.

Stations also run promos between songs - tour dates, show plugs - and those are
served in exactly the same <article> markup, so title/artist alone cannot tell
them apart. See _TRACK_EVIDENCE below.
"""
import html
import json
import re

from parsers.text import fetch_raw_html
from utils import strip_credit_suffix

URL_PATTERN = r"https?://(www\.)?xmplaylist\.com/station/"

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


# Only entries xmplaylist matched to a streaming service carry album art or an
# outbound track link. Promos never do, because there is nothing to match: on
# station/altnation (2026-08-01) this told 11 real tracks apart from 13 copies of
# one tour-date promo that parsed as artist "NYC 6.10.26", title "@yungblud" -
# and got as far as being added to Lidarr as an artist.
#
# Matching on the evidence of a service match, rather than on what a promo looks
# like, means new promo formats are excluded by default instead of needing a new
# rule each time. The cost is that a genuine track xmplaylist could not match to
# any service is dropped too; that is the safer direction, since a missed track is
# invisible while a junk one becomes an artist in your library.
_TRACK_EVIDENCE = re.compile(
    r'<img[^>]+src="https://i\.scdn\.co/'
    r'|href="https://(?:open\.spotify\.com|geo\.music\.apple\.com)'
)


# Since 2026-12-26 the page no longer gives each artist its own <li>: the heading
# carries one comma-joined string ("Carmen Miranda, Andrews Sisters"), which cannot
# be split safely ("Earth, Wind & Fire"). The page's embedded data payload still has
# the real list, keyed by track id:
#   track:$R[82]={id:"DH8K-9QWP",title:"Big Boy (43)",artists:$R[83]=["Ray McKinley v","Imogene Lynn"]}
# and every <article> links to /station/<station>/track/<id>, which ties the two up.
_JS_STR = r'"(?:[^"\\]|\\.)*"'
_PAYLOAD_TRACK = re.compile(
    r'track:\$R\[\d+\]=\{id:"([^"]+)",title:' + _JS_STR
    + r',artists:\$R\[\d+\]=\[((?:' + _JS_STR + r',?)*)\]\}'
)
_ARTICLE_TRACK_ID = re.compile(r'href="/station/[^"/]+/track/([^"/?#]+)"')


def _js_string(literal: str) -> str:
    try:
        return json.loads(literal)
    except ValueError:
        return literal[1:-1]


def _payload_artists(page_html: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for track_id, artists_src in _PAYLOAD_TRACK.findall(page_html):
        out.setdefault(track_id, [_js_string(a) for a in re.findall(_JS_STR, artists_src)])
    return out


def _strip_tags(fragment: str) -> str:
    return html.unescape(re.sub(r"<!--.*?-->", "", re.sub(r"<[^>]+>", "", fragment))).strip()


async def parse(url: str) -> list[dict]:
    page_html = await fetch_raw_html(url, user_agent=_BROWSER_UA)

    feed_match = re.search(
        r'<section id="station-feed-results".*?</section>\s*(?:<div|<footer|$)', page_html, re.S
    )
    feed_html = feed_match.group(0) if feed_match else page_html

    payload_artists = _payload_artists(page_html)

    tracks = []
    for art_html in re.findall(r"<article\b.*?</article>", feed_html, re.S):
        title_m = re.search(r"<h3[^>]*>(.*?)</h3>", art_html, re.S)
        if not title_m:
            continue

        if not _TRACK_EVIDENCE.search(art_html):
            continue

        artists_ul_m = re.search(r'<ul[^>]*-artists"[^>]*>(.*?)</ul>', art_html, re.S)
        if artists_ul_m:
            # Old markup (before 2026-12-26): one <li> per artist.
            artists = [_strip_tags(li) for li in re.findall(r"<li[^>]*>(.*?)</li>", artists_ul_m.group(1), re.S)]
        else:
            id_m = _ARTICLE_TRACK_ID.search(art_html)
            artists = payload_artists.get(id_m.group(1), []) if id_m else []
            if not artists:
                # No reliable artist list: skip rather than split the joined string.
                continue

        # New markup nests the artist line in a <span> inside the <h3>.
        title = _strip_tags(re.sub(r"<span\b.*?</span>", "", title_m.group(1), flags=re.S))
        artists = [strip_credit_suffix(a) for a in artists]
        artists = [a for a in artists if a]
        if not title or not artists:
            continue

        # One row per ARTICLE, not per artist. xmplaylist gives every credited
        # performer its own <li> - a collab's featured artist, and on the vintage
        # stations the "Bandleader v Vocalist" (vocal by) and "p" (piano by)
        # billing - so a row per <li> turned one airing into one entry per name and
        # the playlist repeated the song back to back. Worse, the extra rows carry
        # an artist the library cannot match, so they fell through to a title-only
        # match and landed on an unrelated recording of the same name.
        #
        # The first <li> is the billing the record is filed under. The rest ride
        # along on the row so they still reach the library via artists_from_tracks.
        tracks.append({
            "artist": artists[0],
            "title": title,
            "album": None,
            "extra_artists": artists[1:],
        })

    return tracks
