"""tntenders.gov.in's JSON API (the "GePNIC 2.x" portal, live from 2026-12-06).

On 2026-12-06 the portal replaced its Tapestry pages (``/nicgep/app?page=…``)
with a Vue front end backed by a JSON service at ``/nggepnic_home_service``.
Every old page now answers "Your session in the client area has expired", so
everything this archive reads from tntenders goes through here. The central
portal (eprocure.gov.in, ``cppp.py``) still serves the old pages and keeps the
HTML path; :func:`is_tntenders` is the switch.

What the service looks like, as measured on 2026-12-07:

* A tender is addressed by an opaque ``workItemId`` (22 characters of base64url).
  It is stable across sessions and needs no cookie to use. It is *not* the old
  ``sp`` token re-encoded, so it is learned from a listing or a search and kept
  in ``tenders.work_item_id``.
* ``home/tender-details``, ``home/tender-details-view-more``,
  ``home/get-tender-summary-list`` (bids, evaluation, award) and
  ``home/get-aoc-summary`` take ``{"workItemId": …}`` and need no captcha.
* The listings (``activesearch/active-tender-list``,
  ``active-corrigendum-list``, ``rightmenu/tender-status-list``) need a captcha
  solved into the session for the first page; later pages of the same search
  do not. ``limit`` must be 10…50, and ``sortingOptionValue`` is the option's
  label ("Published Date") or null — anything else is "search criteria is not
  valid".
* ``rightmenu/tender-status-list`` with ``tenderId`` finds any tender, open or
  years closed, which is how a tender we knew by its old ``sp`` token gets its
  ``workItemId``.
* A document is ``POST download/document/validate`` with
  ``{downloadId: workItemId, docCode, fileName, packetType: "", captcha}`` and
  then ``GET download/document`` in the same session. Every document needs its
  own captcha; the trained model reads the new 6-character images (see
  ``captcha.py``) and each accepted answer is saved as a verified label.

The adapters turn the JSON into the shapes the HTML parsers produced
(``parse_detail``, ``parse_listing.parse_result_rows``,
``stage_summary.parse_summary``), with the old page labels as keys, so every
writer downstream — ``pipeline._apply_fields``, ``_apply_documents``,
``store_document``, ``store_summary`` — and every reader of ``raw_json`` keep
working unchanged.
"""

from __future__ import annotations

import base64
import json
import logging
from urllib.parse import parse_qs, urlencode, urlparse

from .captcha import save_verified_label, solve_image
from .util import now_iso

log = logging.getLogger("gepnic")

SERVICE = "/nggepnic_home_service"
PAGE_LIMIT = 50          # the largest page the listings accept
CAPTCHA_ATTEMPTS = 8

# A document's download_url: not fetchable as such (the download is a POST then
# a GET in one session), but it carries everything the download needs and it
# names the service it came from.
DOC_PATH = SERVICE + "/download/document"


class PortalError(RuntimeError):
    """The portal answered, but not with what was asked for."""


def is_tntenders(cfg) -> bool:
    """True for the state portal, whose reads go through this module."""
    try:
        return "tntenders.gov.in" in (cfg.host or "")
    except Exception:  # noqa: BLE001 - a config without [site]
        return False


def _blank(v) -> bool:
    return v is None or (isinstance(v, str) and v.strip() in ("", "null", "None"))


class Api:
    """One portal session. Not thread-safe: give each worker its own."""

    def __init__(self, client):
        self.client = client
        self.cfg = client.cfg
        # The JSON service needs no landing-page bootstrap (and the landing
        # page is the old app).
        client._bootstrapped = True
        self.base = self.cfg.host + SERVICE

    # -- plumbing -----------------------------------------------------------

    def _session(self) -> None:
        """The captcha lives in the service's own session (JSESSIONID on
        /nggepnic_home_service), which ``home/getToken`` opens; without it
        captcha/generate answers 401. It also says whether the service is up."""
        if getattr(self.client, "_gepnic_session", False):
            return
        resp = self.client.get(self.base + "/home/getToken")
        if resp.status_code != 200 or "Server is up" not in resp.text:
            raise PortalError(f"home/getToken: HTTP {resp.status_code} {resp.text[:80]!r}")
        self.client._gepnic_session = True

    def _captcha(self) -> tuple[str, str] | None:
        self._session()
        resp = self.client.get(self.base + "/captcha/generate")
        if resp.status_code == 401:
            # The session lapsed; open a new one once.
            self.client._gepnic_session = False
            self._session()
            resp = self.client.get(self.base + "/captcha/generate")
        if resp.status_code != 200 or not resp.content.startswith(b"\x89PNG"):
            raise PortalError(f"captcha/generate: HTTP {resp.status_code}")
        src = "data:image/png;base64," + base64.b64encode(resp.content).decode()
        # tracked=False: the breaker in captcha.py exists for a gate whose
        # silence means "wrong"; here the portal says so explicitly.
        text = solve_image(src, tracked=False)
        return (src, text) if text else None

    @staticmethod
    def _error(resp) -> str:
        try:
            d = resp.json()
        except ValueError:
            return resp.text[:200]
        det = d.get("error-details") or d.get("error") or d
        return json.dumps(det, ensure_ascii=False)[:300] if not isinstance(det, str) else det

    @staticmethod
    def _captcha_rejected(resp) -> bool:
        if resp.status_code != 400:
            return False
        try:
            d = resp.json()
        except ValueError:
            return False
        det = d.get("error-details")
        text = json.dumps(det) if not isinstance(det, str) else det
        return "captcha" in (text or "").lower() or "captcha" in str(d.get("error", "")).lower()

    def post(self, path: str, body: dict, *, captcha: bool = False) -> dict:
        """POST JSON; with ``captcha`` solve one into the session first, and
        retry a rejected answer with a fresh image."""
        attempts = CAPTCHA_ATTEMPTS if captcha else 1
        last = None
        for _ in range(attempts):
            payload = dict(body)
            solved = None
            if captcha:
                solved = self._captcha()
                if solved is None:
                    continue
                payload["captcha"] = solved[1]
            resp = self.client.post(self.base + path, json=payload,
                                    headers={"Accept": "application/json"})
            if resp.status_code == 200:
                try:
                    data = resp.json()
                except ValueError as exc:
                    raise PortalError(f"{path}: not JSON") from exc
                if solved:
                    save_verified_label(solved[0], solved[1], self.cfg)
                return data
            last = resp
            if captcha and self._captcha_rejected(resp):
                continue
            break
        if last is None:
            raise PortalError(f"{path}: no captcha could be solved")
        raise PortalError(f"{path}: HTTP {last.status_code} {self._error(last)}")

    # -- tenders ------------------------------------------------------------

    def details(self, work_item_id: str) -> dict:
        d = self.post("/home/tender-details", {"workItemId": work_item_id})
        if not isinstance(d.get("tenderDetails"), dict) or not d["tenderDetails"].get("tenderId"):
            raise PortalError("tender-details: no tender in the answer")
        try:
            d["viewMore"] = self.post("/home/tender-details-view-more",
                                      {"workItemId": work_item_id})
        except PortalError as exc:  # optional extras; the page itself is whole
            log.debug("view-more for %s: %s", work_item_id, exc)
        return d

    def summary(self, work_item_id: str) -> dict:
        d = self.post("/home/get-tender-summary-list", {"workItemId": work_item_id})
        if not isinstance(d.get("tenderDetailListDTO"), dict):
            raise PortalError("get-tender-summary-list: no tender in the answer")
        return d

    def aoc(self, work_item_id: str) -> dict:
        d = self.post("/home/get-aoc-summary", {"workItemId": work_item_id})
        if not isinstance(d.get("tenderDetails"), dict):
            raise PortalError("get-aoc-summary: no tender in the answer")
        return d

    _STATUS_BODY = {"tenderId": None, "tenderRefNo": None, "tenderStatusValue": None,
                    "keyword": None, "formOfContractValue": None, "tenderTypeValue": None,
                    "tenderCategoryValue": None, "productCategoryValue": None,
                    "secretariatValue": None, "organisationValue": None,
                    "departmentValue": None, "divisionValue": None,
                    "subDivisionValue": None, "branchValue": None, "blockValue": None,
                    "fromDate": None, "toDate": None}

    def find(self, tender_id: str) -> dict | None:
        """The portal's row for one tender, or None: the status search, then
        the active list. The status search does not return every open tender
        (2026_TCMPF_730904_1, open until 2026-12-10, was missing from it on
        2026-12-07 while the active list had it), so a miss there is not yet
        "the portal does not know this tender"."""
        d = self.post("/rightmenu/tender-status-list",
                      dict(self._STATUS_BODY, tenderId=tender_id,
                           isCountRequest=True, limit=10, offset=0), captcha=True)
        for row in d.get("tenderDetailsDto") or []:
            if row.get("tenderId") == tender_id:
                return row
        d = self.post("/activesearch/active-tender-list",
                      {"tenderId": tender_id, "tenderTitle": None, "sortingOptionValue": None,
                       "limit": 10, "offset": 0, "isCountRequest": True}, captcha=True)
        for row in d.get("tenderDetailListDto") or []:
            if row.get("tenderId") == tender_id:
                return row
        return None

    def status_labels(self) -> list[str]:
        """The tender statuses the status search offers, as the portal names
        them (``home/tender-status-search-criteria``). Cached per client."""
        cached = getattr(self.client, "_gepnic_status_labels", None)
        if cached is not None:
            return cached
        self._session()
        resp = self.client.post(self.base + "/home/tender-status-search-criteria", json={},
                                headers={"Accept": "application/json"})
        if resp.status_code != 200:
            raise PortalError(f"tender-status-search-criteria: HTTP {resp.status_code}")
        try:
            items = resp.json().get("tenderStatus") or []
        except ValueError as exc:
            raise PortalError("tender-status-search-criteria: not JSON") from exc
        labels = []
        for it in items:
            if isinstance(it, str):
                labels.append(it)
            elif isinstance(it, dict):
                v = it.get("stringValue") or it.get("value") or it.get("label")
                if isinstance(v, str):
                    labels.append(v)
        if not labels:
            raise PortalError("tender-status-search-criteria: no statuses in the answer")
        self.client._gepnic_status_labels = labels
        return labels

    def status_pages(self, status: str, date_from: str, date_to: str,
                     max_pages: int | None = None):
        """Pages of the tender-status search for one status label
        ("Cancelled", "Retender", "AOC", …) over YYYY-MM-DD bounds."""
        body = dict(self._STATUS_BODY, tenderStatusValue=status,
                    fromDate=date_from, toDate=date_to)
        return self.pages("/rightmenu/tender-status-list", body=body, max_pages=max_pages)

    def pages(self, path: str, *, sort: str | None = "Published Date",
              max_pages: int | None = None, body: dict | None = None):
        """Yield (rows, total) for each page of a listing, newest first."""
        body = dict(body) if body is not None else {
            "tenderId": None, "tenderTitle": None, "sortingOptionValue": sort}
        body.update({"limit": PAGE_LIMIT, "offset": 0, "isCountRequest": True})
        d = self.post(path, body, captcha=True)
        total = d.get("tendersCount") or 0
        n = 1
        while True:
            rows = d.get("tenderDetailListDto") or d.get("tenderDetailsDto") or []
            yield rows, total
            if not rows or len(rows) < PAGE_LIMIT or (max_pages and n >= max_pages):
                return
            body = dict(body, offset=body["offset"] + PAGE_LIMIT, isCountRequest=False)
            try:
                d = self.post(path, body)
            except PortalError:
                # The session's search can lapse mid-walk; a fresh captcha
                # re-establishes it at the same offset.
                d = self.post(path, dict(body, isCountRequest=True), captcha=True)
            n += 1

    # -- documents ----------------------------------------------------------

    def download(self, url: str):
        """Fetch one document named by a :func:`doc_url`. Returns the response."""
        q = parse_doc_url(url)
        body = {"downloadId": q["wid"], "docCode": q["code"],
                "fileName": q.get("name", ""), "packetType": q.get("packet", "")}
        if q.get("zip"):
            body["fileName"] = ""
            self.post("/download/downloadZipDocuments/validate", body, captcha=True)
            return self.client.get(self.base + "/download/document/ZipDocuments")
        self.post("/download/document/validate", body, captcha=True)
        return self.client.get(self.base + "/download/document")


# -- identifiers ---------------------------------------------------------------

def doc_url(host: str, work_item_id: str, doc_code: str, name: str,
            packet: str = "", zip: bool = False) -> str:
    q = {"wid": work_item_id, "code": doc_code, "name": name}
    if packet:
        q["packet"] = packet
    if zip:
        q["zip"] = "1"
    return f"{host}{DOC_PATH}?{urlencode(q)}"


def is_doc_url(url: str | None) -> bool:
    return bool(url) and DOC_PATH in url


def parse_doc_url(url: str) -> dict:
    q = parse_qs(urlparse(url).query)
    return {k: v[0] for k, v in q.items()}


def tender_url(host: str, work_item_id: str) -> str:
    """detail_url for a tender first seen through the API: an identifier, not
    a page (the new portal has no per-tender address)."""
    return f"{host}{SERVICE}/home/tender-details?{urlencode({'workItemId': work_item_id})}"


def work_item_from_url(url: str | None) -> str | None:
    if not url or SERVICE not in url:
        return None
    return (parse_qs(urlparse(url).query).get("workItemId") or [None])[0]


def remember(conn, tender_id: str, work_item_id: str | None) -> None:
    if work_item_id:
        conn.execute("UPDATE tenders SET work_item_id=? WHERE tender_id=?"
                     " AND work_item_id IS NOT ?", (work_item_id, tender_id, work_item_id))


LOOKUP_MISS_DAYS = 7


def resolve(conn, api: Api, tender_id: str, url: str | None = None) -> str | None:
    """The tender's workItemId: stored, carried in its URL, or searched for.

    None when the search does not find it. That is recorded
    (``lookup_missed_at``) and not searched again for LOOKUP_MISS_DAYS: the
    search is captcha-gated, and a tender it cannot find would otherwise cost
    captchas on every pass of every queue it sits in. A miss is not taken as
    the portal saying the tender has no summary, award or page — the status
    search was seen omitting an open tender — so callers leave it unstamped."""
    row = conn.execute(
        "SELECT work_item_id, source,"
        f" lookup_missed_at IS NOT NULL AND datetime(lookup_missed_at)"
        f" > datetime('now', '-{LOOKUP_MISS_DAYS} days')"
        " FROM tenders WHERE tender_id=?", (tender_id,)).fetchone()
    if row is not None and row[0]:
        return row[0]
    if row is not None and row[1] == "cppp":   # never the state portal's
        return None
    wid = work_item_from_url(url)
    if not wid:
        if row is not None and row[2]:
            return None
        found = api.find(tender_id)
        wid = (found or {}).get("id")
    if wid:
        remember(conn, tender_id, wid)
        conn.execute("UPDATE tenders SET lookup_missed_at=NULL WHERE tender_id=?"
                     " AND lookup_missed_at IS NOT NULL", (tender_id,))
    else:
        conn.execute("UPDATE tenders SET lookup_missed_at=? WHERE tender_id=?",
                     (now_iso(), tender_id))
    conn.commit()
    return wid


# -- adapters: JSON -> the old parsers' shapes ------------------------------------

def list_row(item: dict, host: str) -> dict:
    """A listing item as ``parse_listing.parse_result_rows`` returned it."""
    show = str(item.get("showTenderValue", "true")).lower() != "false"
    return {
        "tender_id": item.get("tenderId"),
        "title": item.get("tenderTitle"),
        "reference_number": (item.get("tenderRefNo") or "").strip() or None,
        "organisation_chain": item.get("orgChain"),
        "published_raw": item.get("publishDate"),
        "closing_raw": item.get("closingDate"),
        "opening_raw": item.get("openingDate"),
        "value_raw": item.get("tenderValue") if show else None,
        "detail_url": tender_url(host, item["id"]) if item.get("id") else None,
        "work_item_id": item.get("id"),
    }


def _s(v) -> str | None:
    if _blank(v):
        return None
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


# The old detail page's labels, keyed by where the same value sits in the JSON.
# These strings are what raw_json has always held and what its readers query
# (db.py CRITERIA_FLAGS, statutory.py, value_estimate, the tender page).
_FIELDS = [
    ("Organisation Chain", "tenderDetails", "orgChain"),
    ("Tender Reference Number", "tenderDetails", "tenderRefNo"),
    ("Tender ID", "tenderDetails", "tenderId"),
    ("Withdrawal Allowed", "tenderBasicDetails", "isAllowWithdrawl"),
    ("Tender Type", "tenderBasicDetails", "tenderType"),
    ("Form Of Contract", "tenderBasicDetails", "formOfContract"),
    ("Tender Category", "tenderBasicDetails", "tenderCategory"),
    ("No. of Covers", "tenderBasicDetails", "noOfCovers"),
    ("General Technical Evaluation Allowed", "tenderBasicDetails", "isAllowGte"),
    ("ItemWise Technical Evaluation Allowed", "tenderBasicDetails", "isAllowItemwiseTechEval"),
    ("Payment Mode", "tenderBasicDetails", "paymentMode"),
    ("Is Multi Currency Allowed For BOQ", "tenderBasicDetails", "isAllowMultiCurrencyForBOQ"),
    ("Is Multi Currency Allowed For Fee", "tenderBasicDetails", "isAllowMultiCurrencyForFee"),
    ("Allow Two Stage Bidding", "tenderBasicDetails", "isAllowTwoStageBidding"),
    ("Tender Fee in ₹", "tenderFeeDetails", "tenderFee"),
    ("Processing Fee in ₹", "tenderFeeDetails", "processingFee"),
    ("Fee Payable To", "tenderFeeDetails", "feePayableTo"),
    ("Fee Payable At", "tenderFeeDetails", "feePayableAt"),
    ("Tender Fee Exemption Allowed", "tenderFeeDetails", "exemptionAllowed"),
    ("EMD Amount in ₹", "emdfeeDetails", "emdAmount"),
    ("EMD Exemption Allowed", "emdfeeDetails", "emdExemptionAllowed"),
    ("EMD Fee Type", "emdfeeDetails", "emdFeeType"),
    ("EMD Percentage", "emdfeeDetails", "emdPercentage"),
    ("EMD Payable To", "emdfeeDetails", "emdPayableTo"),
    ("EMD Payable At", "emdfeeDetails", "emdPayableAt"),
    ("BG Required", "emdfeeDetails", "bgRequired"),
    ("eBG Required", "emdfeeDetails", "ebgRequired"),
    ("Minimum Direct EMD Payment in ₹", "emdfeeDetails", "minDirectEmdAmount"),
    ("Title", "tenderWorkItemDetails", "tenderTitle"),
    ("Work Description", "tenderWorkItemDetails", "workDescription"),
    ("NDA/Pre Qualification", "tenderWorkItemDetails", "preQualDetails"),
    ("Independent External Monitor/Remarks", "tenderWorkItemDetails", "remarks"),
    ("Tender Value in ₹", "tenderWorkItemDetails", "tenderValue"),
    ("Product Category", "tenderWorkItemDetails", "productCategory"),
    ("Sub category", "tenderWorkItemDetails", "productSubCategory"),
    ("Contract Type", "tenderWorkItemDetails", "contractType"),
    ("Bid Validity(Days)", "tenderWorkItemDetails", "bidValidity"),
    ("Period Of Work(Days)", "tenderWorkItemDetails", "periodOfWork"),
    ("Location", "tenderWorkItemDetails", "location"),
    ("Pincode", "tenderWorkItemDetails", "pincode"),
    ("Pre Bid Meeting Place", "tenderWorkItemDetails", "prebidMeetingPlace"),
    ("Pre Bid Meeting Address", "tenderWorkItemDetails", "prebidMeetingAddress"),
    ("Pre Bid Meeting Date", "tenderWorkItemDetails", "preBidMeetingDate"),
    ("Bid Opening Place", "tenderWorkItemDetails", "bidOpeningPlace"),
    ("Should Allow NDA Tender", "tenderWorkItemDetails", "allowNDATender"),
    ("Allow Preferential Bidder", "tenderWorkItemDetails", "allowPrefBidder"),
    ("Enable Media Publish Date", "tenderWorkItemDetails", "enableMediaPublishDate"),
    ("Enable Tender Bulletin Date", "tenderWorkItemDetails", "enableBulletinDate"),
    ("Tenderer Class", "tenderWorkItemDetails", "tenderClass"),
    ("Media Publish Date", "tenderCriticalDates", "mediaPublishDate"),
    ("Tender Bulletin Date", "tenderCriticalDates", "tenderBulletinDate"),
    ("Published Date", "tenderCriticalDates", "publishDate"),
    ("Bid Opening Date", "tenderCriticalDates", "bidOpeningDate"),
    ("Financial Bid Opening Date", "tenderCriticalDates", "finBidOpeningDate"),
    ("Document Download / Sale Start Date", "tenderCriticalDates", "docSaleStartDate"),
    ("Document Download / Sale End Date", "tenderCriticalDates", "docSaleEndDate"),
    ("Clarification Start Date", "tenderCriticalDates", "clarificationStartDate"),
    ("Clarification End Date", "tenderCriticalDates", "clarificationEndDate"),
    ("Bid Submission Start Date", "tenderCriticalDates", "bidSubStartDate"),
    ("Bid Submission End Date", "tenderCriticalDates", "bidSubEndDate"),
    ("Name", "tenderInvitingAuthority", "invitingOfficer"),
    ("Address", "tenderInvitingAuthority", "invitingOfficerAddress"),
]

# JSON list -> the section name the old page captioned it with. Those strings
# are load-bearing: retention.IRREPLACEABLE / PORTAL_DURABLE and value_estimate
# select on them, and a section not named there is kept forever by default.
_DOC_SECTIONS = [
    ("nitDocuments", "NIT Document"),
    ("preBidMeetingDocuments", "PreBid Meeting Document"),
    ("workItemDocuments", "Work Item Documents"),
    ("ndaDocuments", "NDA Documents"),
    ("oiddocuments", "Other Important Documents"),
]


# Sections the portal serves only as one zip per section.
_ZIP_ONLY = {"Work Item Documents", "NDA Documents"}


def _size(v) -> str | None:
    try:
        return f"{float(v):.2f}"
    except (TypeError, ValueError):
        return _s(v)


def parsed_detail(d: dict, host: str) -> dict:
    """``tender-details`` JSON as ``parse_detail.parse_detail`` returned it."""
    td = d.get("tenderDetails") or {}
    info = d.get("tenderOtherInfo") or {}
    groups = {"tenderDetails": td}
    for k, v in info.items():
        if isinstance(v, dict):
            groups[k] = v
    fields: dict[str, str] = {}
    for label, group, key in _FIELDS:
        val = _s((groups.get(group) or {}).get(key))
        if val is not None:
            fields[label] = val
    wi = info.get("tenderWorkItemDetails") or {}
    if str(wi.get("showTenderValue", "true")).lower() == "false":
        fields.pop("Tender Value in ₹", None)

    wid = td.get("id")
    blocked = bool(info.get("docDownBlock"))
    documents: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for key, section in _DOC_SECTIONS:
        docs = [d for d in info.get(key) or [] if _s(d.get("documentName"))]
        zipped = section in _ZIP_ONLY
        for doc in docs:
            name = _s(doc.get("documentName"))
            if (name, section) in seen:
                continue
            seen.add((name, section))
            code = doc.get("docCode")
            documents.append({
                "filename": name,
                "section": section,
                "document_type": _s(doc.get("documentType")),
                "description": _s(doc.get("description")),
                "declared_size": _size(doc.get("docSize")),
                # Work-item and NDA files have no single-file download (the
                # portal answers "could not be processed"); they arrive in the
                # section's zip below and download_docs.explode_bundle marks
                # these rows captured by filename, as it did with the old page.
                "download_url": (doc_url(host, wid, code, name)
                                 if wid and code and not blocked and not zipped else None),
            })
        if zipped and docs and wid and not blocked and docs[0].get("docCode"):
            # Named as the old page's bundle was, so a tender captured before
            # the rebuild keeps its captured bundle row instead of gaining a
            # second one.
            slug = section.replace(" ", "_")
            documents.append({
                "filename": f"{slug}.zip",
                "section": section,
                "document_type": "zip-bundle",
                "description": "All documents in this section (server-generated zip)",
                "declared_size": None,
                "download_url": doc_url(host, wid, docs[0]["docCode"], "", zip=True,
                                        packet=_s(docs[0].get("packetType")) or ""),
            })
    corrigenda = [{"title": _s(c.get("corrigendumTitle")), "type": _s(c.get("corrigendumType")),
                   "work_item_arc_id": c.get("workItemArcId")}
                  for c in info.get("tenderCorrigendums") or []]
    return {"fields": fields, "documents": documents, "corrigenda": corrigenda}


def _money(v) -> str | None:
    s = _s(v)
    return s


def parsed_summary(d: dict, host: str) -> dict | None:
    """``get-tender-summary-list`` as ``stage_summary.parse_summary`` returned
    it, or None for a tender with nothing to summarise yet (no bid opened)."""
    t = d.get("tenderDetailListDTO") or {}
    other = d.get("tenderSummaryOtherDetails") or {}
    wid = t.get("id")
    out = {"tender_id": t.get("tenderId"), "reference_number": _s(t.get("tenderRefNo")),
           "organisation_chain": t.get("orgChain"), "title": _s(t.get("tenderTitle")),
           "bids": [], "financial_evaluation": [], "awarded": [], "stages": {},
           "documents": []}
    for b in other.get("bidsList") or []:
        out["bids"].append({"bid_number": _s(b.get("bidderNumber")), "bidder": _s(b.get("bidderName")),
                            "submitted_at": _s(b.get("bidSubmittedDate")),
                            "status": _s(b.get("bidStatus")), "remarks": _s(b.get("bidReason")),
                            "status_updated_at": _s(b.get("bidUpdatedDate"))})
    for b in other.get("finEvalBidsList") or []:
        out["financial_evaluation"].append({
            "bid_number": _s(b.get("bidNumber")), "bidder": _s(b.get("tendererName") or b.get("bidder")),
            "value": _money(b.get("evaluatorValue")), "rank": _s(b.get("bidRank"))})
    for b in other.get("aocBidsList") or []:
        out["awarded"].append({"bid_number": _s(b.get("bidNumber")), "bidder": _s(b.get("tendererName")),
                               "currency": _s(b.get("currencyName")),
                               "awarded_value": _money(b.get("contractValue"))})

    def doc(name, code, label, portal_name=None, size_kb=None):
        # name: what the archive stores it as (the old page's link text, so a
        # copy already held is recognised by stage_summary.doc_unchanged);
        # portal_name: the file name the download request must carry.
        portal_name = portal_name or name
        if name and code and wid and str(portal_name) not in ("None", ""):
            size = _size(size_kb)
            out["documents"].append({
                "name": str(name),
                "label": f"{name} ( {size} KB )" if size else label,
                "href": doc_url(host, wid, code, str(portal_name))})

    op = other.get("technicalOpeningSummary") or {}
    if op:
        out["stages"]["bid_opening"] = {k: v for k, v in {
            "Type": _s(op.get("summaryType")), "Summary": _s(op.get("summary")),
            "Updated By": _s(op.get("opener")), "Updated On": _s(op.get("updatedDate")),
            "Document": _s(op.get("summaryDoc")),
            "BOQ Comparative Chart": "BOQ Comparative Chart" if op.get("viewBoq") else None,
        }.items() if v is not None}
        if op.get("viewBoq"):
            doc("BOQ Comparative Chart", op.get("boqDocCode"), "BOQ Comparative Chart",
                portal_name=op.get("boqFileName") or "boqcomparativechart.xlsx")
        if op.get("summaryDoc") not in (None, "None"):
            doc(op.get("summaryDoc"), op.get("docCode"), "Bid opening summary")
    fo = other.get("financialOpeningSummary") or {}
    if fo:
        out["stages"]["finance_opening"] = {k: _s(v) for k, v in fo.items()
                                            if not isinstance(v, (dict, list)) and _s(v) is not None}
    for key, stage, prefix in (("technicalEvalSummary", "technical_evaluation", "technical"),
                               ("financialEvalSummary", "finance_evaluation", "finance")):
        ev = other.get(key) or {}
        if not ev:
            continue
        out["stages"][stage] = {k: v for k, v in {
            "Committee Chairperson/Co-ordinator Name": _s(ev.get("chairpersonName")),
            "Committee Chairperson/Co-ordinator Type": _s(ev.get("chairpersonType")),
            "Committee Members": _s(ev.get("committeeAdd")),
            "Updated By": _s(ev.get("uploadedBy")),
            # The old page wrote "Updated on" in the finance block only, and
            # readers (web/blog_scams.py, web/dates.py) use that spelling.
            ("Updated on" if prefix == "finance" else "Updated On"): _s(ev.get("uploadedDate")),
            "Document": (f"{ev.get('fileName')} ( {_size(ev.get('fileSize'))} KB )"
                         if ev.get("fileName") else None),
        }.items() if v is not None}
        doc(ev.get("fileName"), ev.get("docCode"), f"{prefix.title()} evaluation summary",
            size_kb=ev.get("fileSize"))
    aoc = other.get("aocDetails") or {}
    if aoc:
        out["stages"]["aoc"] = {k: v for k, v in {
            "Contract Date": _s(aoc.get("contractDate")),
            "Total Contract Value": (f"{aoc.get('currencyName') or 'INR'} {aoc.get('contractValue')}"
                                     if aoc.get("contractValue") else None),
            "Work Completion Period in days": _s(aoc.get("completionPeriod")),
            "Updated By": _s(aoc.get("tendererName")),
            "Updated on": _s(aoc.get("signedDate")),
            "AOC document": (f"{aoc.get('fileName')} ( {_size(aoc.get('fileSize'))} KB )"
                             if aoc.get("fileName") else None),
            "AOC Description": _s(aoc.get("description")),
            "Letter of Award": _s(aoc.get("letterOfAward")),
        }.items() if v is not None}
        doc(aoc.get("fileName"), aoc.get("docCode"), "AOC document", size_kb=aoc.get("fileSize"))
    for r in other.get("tenderRevocationSummaryList") or []:
        out["stages"].setdefault("revocation", []).append(
            {k: _s(v) for k, v in r.items() if not isinstance(v, (dict, list))})
    if other.get("tenderCancellationMsg"):
        out["stages"]["cancellation"] = {"Message": _s(other.get("tenderCancellationMsg"))}
    out["stages"]["process"] = [
        {"stage": _s(p.get("objectOne")), "state": _s(p.get("objectTwo"))}
        for lst in (d.get("tenderProcessList") or {}).values() for p in (lst or [])]
    if not out["stages"]["process"]:
        out["stages"].pop("process")
    if not (out["bids"] or out["financial_evaluation"] or out["awarded"]
            or set(out["stages"]) - {"process"}):
        return None
    return out


def is_work_item_id(handle: str | None) -> bool:
    """A new-portal key (22 chars of base64url) rather than an old ``sp``
    token, every one of which is 25 characters ending in "=" (747,869 of them
    checked on 2026-12-07)."""
    return bool(handle) and len(handle) == 22 and "=" not in handle


def work_item_for(api: Api, tender_id: str, handle: str | None) -> str | None:
    """The workItemId for a queue row's handle, searching when it is an old
    sp token. None when the portal's search does not know the tender."""
    if is_work_item_id(handle):
        return handle
    found = api.find(tender_id)
    return (found or {}).get("id")


def fetch_document(api: Api, url: str) -> tuple[bytes, str | None]:
    """Bytes and content type of one document, or PortalError."""
    resp = api.download(url)
    ctype = resp.headers.get("Content-Type", "")
    if resp.status_code != 200 or not resp.content:
        raise PortalError(f"download: HTTP {resp.status_code}")
    head = resp.content[:200].lstrip().lower()
    if head.startswith(b"<!doctype html") or head.startswith(b"<html") or head.startswith(b"{"):
        raise PortalError(f"download: not a document ({ctype})")
    return resp.content, ctype
