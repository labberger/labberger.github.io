"""
PubMed (NLM) style formatting for citations, advisee bolding, and
preprint/talk/poster labels.

Used by cite.py after a citation has been generated (by Manubot or by hand)
and merged with the fields entered in _data/sources.yaml.
"""

import os
import re
import json
import time
import unicodedata
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import quote
from util import *


# ncbi e-utilities (an optional NCBI_API_KEY env var raises the rate limit)
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
API_KEY = os.environ.get("NCBI_API_KEY", "")

# extra advisees not listed on the group page, one name per line
ADVISEES_FILE = Path("_cite/advisees.yaml")

# labels that can be shown after the venue, as PubMed does for "[Preprint]"
LABELS = {"preprint": "Preprint", "talk": "Talk", "poster": "Poster"}

# id prefixes and venues that mean a source is a preprint
PREPRINT_DOI_PREFIXES = (
    "10.1101/19",  # biorxiv/medrxiv (2019-...), not cold spring harbor journals
    "10.1101/20",
    "10.64898/",  # biorxiv/medrxiv dois from late 2025 on
    "10.48550/",  # arxiv
    "10.21203/",  # research square
    "10.26434/",  # chemrxiv
    "10.2139/ssrn",  # ssrn
    "10.20944/preprints",
)
PREPRINT_VENUES = (
    "biorxiv",
    "medrxiv",
    "arxiv",
    "research square",
    "res sq",
    "chemrxiv",
    "ssrn",
)

MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def eutils(path):
    """
    query ncbi e-utilities, politely (max ~3 requests/second without a key)
    """
    url = EUTILS + path + (f"&api_key={API_KEY}" if API_KEY else "")
    time.sleep(0.12 if API_KEY else 0.4)
    return json.loads(urlopen(Request(url=url)).read())


@log_cache
@cache.memoize(name="pubmed-doi", expire=30 * (60 * 60 * 24))
def doi_to_pmid(doi):
    """
    find the pubmed id of a doi, or "" if pubmed doesn't have it
    """
    term = quote(f'"{doi}"[doi]')
    ids = get_safe(eutils(f"esearch.fcgi?db=pubmed&retmode=json&term={term}"), "esearchresult.idlist", [])
    return ids[0] if len(ids) == 1 else ""


@log_cache
@cache.memoize(name="pubmed-summary-v2", expire=30 * (60 * 60 * 24))
def pubmed_summary(pmid):
    """
    get the pubmed summary record of a pubmed id
    """
    # (not get_safe: it would turn the numeric pmid key into a list index)
    result = get_safe(eutils(f"esummary.fcgi?db=pubmed&retmode=json&id={pmid}"), "result", {})
    record = result.get(str(pmid), {})
    if not record or "error" in record:
        raise Exception(f"PubMed has no record {pmid}")
    return record


def strip_accents(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def clean(text):
    """
    collapse whitespace and drop html tags (e.g. <i> in crossref titles)
    """
    text = re.sub(r"<[^>]+>", "", str(text or ""))
    return re.sub(r"\s+", " ", text.replace(" ", " ")).strip()


def initials(given):
    """
    "Bonnie" -> "B", "Brian L." -> "BL", "Jean-Philippe" -> "JP"
    """
    parts = re.split(r"[\s.\-]+", clean(given))
    return "".join(p[0].upper() for p in parts if p and p[0].isalpha())


def pubmed_name(family="", given="", literal=""):
    """
    format one author the way pubmed does: "Berger B"
    """
    family, given = clean(family), clean(given)
    if family:
        return f"{family} {initials(given)}".strip()
    return to_pubmed_name(literal)


def to_pubmed_name(name):
    """
    convert a free-text author name to pubmed form. names already in pubmed
    form ("Berger B", "Bryan AW Jr") or written "Family, Given" are handled;
    otherwise the last word is taken as the family name ("Bonnie Berger").
    write multi-word family names in pubmed form in sources.yaml, e.g.
    "Lavista Ferres J".
    """
    name = clean(name).replace("*", "")
    if not name or name == "...":
        return name
    if "," in name:
        family, given = name.split(",", 1)
        return pubmed_name(family, given)
    words = name.split(" ")
    suffix = ""
    if len(words) > 2 and words[-1].rstrip(".") in ("Jr", "Sr", "II", "III", "IV"):
        suffix = " " + words.pop().rstrip(".")
    # already "Family INITIALS"
    if len(words) >= 2 and re.fullmatch(r"[A-Z]{1,4}", words[-1]):
        return name
    if len(words) == 1:
        return name
    return pubmed_name(words[-1], " ".join(words[:-1])) + suffix


def name_key(name):
    """
    key to match an author against the advisee list: (family, first initial)
    """
    name = to_pubmed_name(name)
    name = re.sub(r" (Jr|Sr|II|III|IV)$", "", name)
    words = name.split(" ")
    if len(words) < 2:
        return (strip_accents(name).lower(), "")
    family = " ".join(words[:-1])
    return (strip_accents(family).lower(), words[-1][0].upper())


def load_advisees():
    """
    advisees = current members (_members/*.md), alumni listed on the group
    page (group/index.md), and anyone in _cite/advisees.yaml
    """
    names = []

    for file in Path("_members").glob("*.md"):
        match = re.search(r"^name:\s*(.+)$", file.read_text(encoding="utf8"), re.M)
        if match:
            names.append(match.group(1).strip().strip("\"'"))

    group = Path("group/index.md")
    if group.is_file():
        text = group.read_text(encoding="utf8")
        text = text.split("Lab Alumni", 1)[-1]
        for line in text.splitlines():
            # "[Name](link)&ensp;(...)" or "Name&ensp;(...)"
            match = re.match(r"^\[?([^\]\(&<{]+?)\]?(\([^)]*\))?\s*&ensp;", line.strip())
            if match:
                names.append(match.group(1).strip())

    if ADVISEES_FILE.is_file():
        names += [str(n) for n in (load_data(ADVISEES_FILE) or [])]

    # bonnie herself is never bolded as her own advisee
    return {name_key(n) for n in names if n} - {name_key("Berger B")}


def is_preprint_id(_id):
    _id = str(_id or "").lower()
    if _id.startswith("arxiv:"):
        return True
    return _id.startswith("doi:") and _id[4:].startswith(PREPRINT_DOI_PREFIXES)


def is_preprint_venue(venue):
    return any(v in str(venue or "").lower() for v in PREPRINT_VENUES)


def date_text(parts):
    """
    [2024, 6, 25] -> "2024 Jun 25"
    """
    parts = [p for p in (parts or []) if p]
    text = str(parts[0]) if parts else ""
    if len(parts) > 1:
        text += " " + MONTHS[int(parts[1]) - 1]
    if len(parts) > 2:
        text += f" {int(parts[2])}"
    return text


def journal_text(venue, date, volume="", issue="", pages=""):
    """
    nlm journal citation: "Proc Natl Acad Sci U S A. 2024 Jun 25;121(26):e2405840121"
    """
    text = clean(venue).rstrip(".")
    if text.lower() == "openrxiv":
        text = "bioRxiv"
    if date:
        text += f". {date}" if text else date
    location = clean(volume)
    if issue:
        location += f"({clean(issue)})"
    if location:
        text += f";{location}"
    if pages:
        text += f":{clean(pages)}"
    return text


def from_pubmed(record):
    """
    citation fields from a pubmed summary record
    """
    authors = [a["name"] for a in get_safe(record, "authors", []) if a.get("authtype") == "Author"]
    venue = get_safe(record, "source", "")
    ids = {i["idtype"]: i["value"] for i in get_safe(record, "articleids", [])}
    preprint = "Preprint" in get_safe(record, "pubtype", [])
    pages = get_safe(record, "pages", "")
    if not pages:
        # article numbers, e.g. "e2405840121"; skip "doi: ..." / "pii: ..." entries
        elocation = [e.strip() for e in re.split(r"\.\s+", get_safe(record, "elocationid", ""))]
        pages = next((e for e in elocation if e and not re.match(r"^(doi|pii):", e)), "")
    if preprint and not pages:
        # pubmed cites preprints by server id: "arXiv:2409.17808", "2025.03.09.642188"
        if venue.lower() == "arxiv":
            pages = "arXiv:" + re.sub(r"^arxiv:", "", ids.get("pii", ""), flags=re.I)
        elif ids.get("doi", ""):
            pages = ids["doi"].split("/", 1)[-1]
    return {
        "authors": authors,
        "venue": venue,
        "pubdate": get_safe(record, "pubdate", "") or get_safe(record, "epubdate", ""),
        "volume": get_safe(record, "volume", ""),
        "issue": get_safe(record, "issue", ""),
        "pages": pages,
        "pmid": get_safe(record, "uid", ""),
        "preprint": preprint,
        "sortpubdate": get_safe(record, "sortpubdate", ""),
        "title": get_safe(record, "title", ""),
    }


def format_citation(citation, source, advisees):
    """
    rewrite a merged citation (generated + user-entered fields) in pubmed style
    """
    _id = str(get_safe(citation, "id", "")).strip()

    # look up the source on pubmed: by pmid, or by doi
    pubmed = {}
    pmid = str(get_safe(source, "pmid", "") or "")
    if not pmid and _id.lower().startswith("pubmed:"):
        pmid = _id.split(":", 1)[1]
    if not pmid and _id.lower().startswith("doi:"):
        try:
            pmid = doi_to_pmid(_id[4:])
        except Exception as e:
            log(f"PubMed lookup failed: {e}", 2, "WARNING")
    if pmid:
        try:
            pubmed = from_pubmed(pubmed_summary(pmid))
            citation["pmid"] = pmid
        except Exception as e:
            log(f"PubMed lookup failed: {e}", 2, "WARNING")

    csl = get_safe(citation, "_csl", {}) or {}

    # date: crossref often only knows the year (e.g. arxiv); pubmed knows more
    date = str(get_safe(citation, "date", ""))
    if "date" not in source and pubmed.get("sortpubdate") and (not date or date.endswith("-01-01")):
        citation["date"] = format_date(pubmed["sortpubdate"][:10].replace("/", "-"))

    # authors, in pubmed form. user-entered authors win.
    if "authors" in source:
        authors = [to_pubmed_name(a) for a in source["authors"]]
    elif pubmed.get("authors"):
        authors = pubmed["authors"]
    elif csl.get("authors"):
        authors = [pubmed_name(**a) for a in csl["authors"]]
    else:
        authors = [to_pubmed_name(a) for a in get_safe(citation, "authors", [])]

    # bold advisees who are first or second author
    for index in range(min(2, len(authors))):
        if name_key(authors[index]) in advisees:
            authors[index] = f"**{authors[index]}**"
    citation["authors"] = authors

    # title (crossref/manubot title preferred, it keeps symbols like "CD4+")
    title = clean(get_safe(citation, "title", "")) or clean(pubmed.get("title", ""))
    citation["title"] = title.rstrip(".") if not title.endswith("..") else title

    # label: given in sources.yaml, or detected
    label = str(get_safe(source, "label", "")).strip().lower()
    if not label and "publisher" not in source:
        venue = pubmed.get("venue") or csl.get("venue") or get_safe(citation, "publisher", "")
        if pubmed.get("preprint") or is_preprint_id(_id) or is_preprint_venue(venue):
            label = "preprint"
    label = LABELS.get(label, label.title())

    # venue, in nlm journal citation form, unless the user wrote it out
    if "publisher" in source:
        venue = clean(source["publisher"])
    elif pubmed.get("venue"):
        # pubmed summaries lack some article numbers (e.g. "e20230707"); crossref has them
        pages = pubmed["pages"] or csl.get("pages", "")
        venue = journal_text(pubmed["venue"], pubmed["pubdate"], pubmed["volume"], pubmed["issue"], pages)
    elif csl:
        name = csl.get("venue", "") or get_safe(citation, "publisher", "")
        if label == "Preprint" and _id.lower().startswith("doi:10.48550/arxiv."):
            name, csl["pages"] = "arXiv", "arXiv:" + _id.split("arxiv.", 1)[-1].split("arXiv.", 1)[-1]
        venue = journal_text(name, date_text(csl.get("date")), csl.get("volume"), csl.get("issue"), csl.get("pages"))
    else:
        venue = clean(get_safe(citation, "publisher", ""))

    # pubmed puts the label right after the venue name: "bioRxiv [Preprint]. 2025 ..."
    venue = re.sub(r"^ArXiv\b", "arXiv", venue)
    if label and f"[{label}]" not in venue:
        match = re.match(r"^(.*?)(\. \d{4}.*)?$", venue)
        venue = f"{match.group(1)} [{label}]{match.group(2) or ''}".strip()
    citation["publisher"] = venue
    if label:
        citation["label"] = label

    # published version of a preprint: keep a link to the preprint
    preprint = str(get_safe(source, "preprint", "") or "").strip()
    if preprint:
        link = preprint
        if preprint.lower().startswith("doi:"):
            link = "https://doi.org/" + preprint[4:]
        elif preprint.lower().startswith("arxiv:"):
            link = "https://arxiv.org/abs/" + preprint[6:]
        buttons = list(get_safe(citation, "buttons", []) or [])
        if not any(get_safe(b, "type", "") == "preprint" for b in buttons):
            buttons.append({"type": "preprint", "link": link})
        citation["buttons"] = buttons

    citation.pop("_csl", None)
    return citation
