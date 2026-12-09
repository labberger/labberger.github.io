"""
weekly check for new publications, run by the on-schedule workflow before cite.py

1. searches pubmed for bonnie berger's recent papers and appends any that are
   not yet in _data/sources.yaml to the end of that file
2. finds preprints in _data/sources.yaml that have since been published
   (via crossref "is-preprint-of" links, or a pubmed record with the same
   title) and switches the entry to the published doi, keeping the preprint
   as "preprint:"

the workflow then opens a pull request, so a lab member can review the
proposed entries before they appear on the site. to reject a proposal for
good, keep the entry and add "remove: true" to it.

usage: python _cite/propose.py [summary-file.md]
"""

import re
import sys
import json
import time
import difflib
from datetime import date
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import quote
from util import *
from pubmed_style import eutils, is_preprint_id, clean, strip_accents


# pubmed search for the lab's papers. "Bonnie G Berger" (exercise science) is a
# different author.
TERM = 'Berger Bonnie[au] NOT "Bowling Green"[ad]'

# only propose papers added to pubmed on or after this date
SINCE = "2024/06/01"

SOURCES = Path("_data/sources.yaml")
CITATIONS = Path("_data/citations.yaml")

# publication types and titles that are never proposed
SKIP_TYPES = {"Published Erratum", "Retraction of Publication", "Retracted Publication"}
SKIP_TITLE = re.compile(r"^(author )?(correction|erratum|corrigendum|retraction)\b", re.I)


def norm_id(_id):
    """
    "doi:10.1101/ABC" -> "doi:10.1101/abc", for comparing ids
    """
    _id = str(_id or "").strip().lower()
    return _id if ":" in _id else ""


def norm_title(title):
    title = strip_accents(clean(title)).lower()
    return re.sub(r"[^a-z0-9]+", " ", title).strip()


def similar(a, b):
    return difflib.SequenceMatcher(None, norm_title(a), norm_title(b)).ratio() >= 0.9


def crossref_published_version(doi):
    """
    doi of the published version of a preprint, from crossref, or ""
    """
    url = f"https://api.crossref.org/works/{quote(doi)}"
    request = Request(url=url, headers={"User-Agent": "lab-website-citations (https://github.com/labberger)"})
    time.sleep(1)
    message = get_safe(json.loads(urlopen(request).read()), "message", {})
    published = get_safe(message, "relation.is-preprint-of", [])
    published = [p for p in published if get_safe(p, "id-type", "") == "doi"]
    return get_safe(published, "0.id", "")


def main():
    summary_file = Path(sys.argv[1]) if len(sys.argv) > 1 else None

    text = SOURCES.read_text(encoding="utf8")
    sources = load_data(SOURCES) or []
    citations = load_data(CITATIONS) if CITATIONS.is_file() else []

    # everything already known: ids, preprint ids, pmids, titles
    known_ids = set()
    titles = []
    for entry in sources + (citations or []):
        known_ids.add(norm_id(get_safe(entry, "id", "")))
        known_ids.add(norm_id(get_safe(entry, "preprint", "")))
        if get_safe(entry, "pmid", ""):
            known_ids.add(f"pubmed:{entry['pmid']}")
        if get_safe(entry, "title", ""):
            titles.append(entry["title"])
    known_ids.discard("")

    # preprints listed on the site, by title, that might now be published
    preprints = {}
    for entry in citations or []:
        _id = get_safe(entry, "id", "")
        if is_preprint_id(_id) and not get_safe(entry, "preprint", ""):
            preprints[_id] = get_safe(entry, "title", "")

    added = []
    upgraded = []

    def upgrade(old_id, new_id, note):
        """
        switch a sources.yaml entry from a preprint id to its published id
        """
        nonlocal text
        pattern = re.compile(rf"^(\s*)- id: {re.escape(old_id)}[ \t]*$", re.M | re.I)
        match = pattern.search(text)
        if not match or norm_id(new_id) in known_ids:
            return False
        indent = match.group(1)
        replacement = f"{indent}- id: {new_id}\n{indent}  preprint: {old_id}"
        text = text[: match.start()] + replacement + text[match.end() :]
        known_ids.add(norm_id(new_id))
        upgraded.append(f"{old_id} → {new_id} ({note})")
        return True

    log("Checking preprints for published versions")
    for entry in sources:
        _id = str(get_safe(entry, "id", ""))
        if not _id.lower().startswith("doi:") or not is_preprint_id(_id):
            continue
        if get_safe(entry, "remove", False):
            continue
        try:
            published = crossref_published_version(_id[4:])
        except Exception as e:
            log(f"{_id}: {e}", 1, "WARNING")
            continue
        if published:
            log(f"{_id} published as {published}", 1)
            upgrade(_id, f"doi:{published}", "Crossref")

    log("Searching PubMed")
    term = quote(f"{TERM} AND {SINCE}:3000[edat]")
    pmids = get_safe(eutils(f"esearch.fcgi?db=pubmed&retmode=json&retmax=500&term={term}"), "esearchresult.idlist", [])
    log(f"{len(pmids)} PubMed record(s) since {SINCE}", 1)

    records = []
    for start in range(0, len(pmids), 100):
        batch = ",".join(pmids[start : start + 100])
        result = get_safe(eutils(f"esummary.fcgi?db=pubmed&retmode=json&id={batch}"), "result", {})
        records += [result[uid] for uid in get_safe(result, "uids", [])]

    new_entries = []
    for record in sorted(records, key=lambda r: get_safe(r, "sortpubdate", ""), reverse=True):
        pmid = get_safe(record, "uid", "")
        title = clean(get_safe(record, "title", ""))
        types = set(get_safe(record, "pubtype", []))
        if types & SKIP_TYPES or SKIP_TITLE.match(title):
            continue
        ids = {i["idtype"]: i["value"] for i in get_safe(record, "articleids", [])}
        doi = ids.get("doi", "")
        _id = f"doi:{doi}" if doi else f"pubmed:{pmid}"
        if norm_id(_id) in known_ids or f"pubmed:{pmid}" in known_ids:
            continue

        # published version of a preprint already on the site?
        if doi and not is_preprint_id(_id) and "Preprint" not in types:
            match = next((p for p, t in preprints.items() if similar(t, title)), None)
            if match and upgrade(match, _id, f"PubMed {pmid}, same title"):
                continue

        # same work under a different id (e.g. pubmed vs arxiv doi)
        if any(similar(t, title) for t in titles):
            continue

        authors = get_safe(record, "authors", [])
        first = get_safe(authors, "0.name", "").split(" ")[0] or "Unknown"
        year = get_safe(record, "sortpubdate", "")[:4]
        venue = get_safe(record, "source", "")
        new_entries.append(f"# {first} {year}, {venue}: {title}\n- id: {_id}\n")
        added.append(f"{_id} — {first} {year}, {venue}: {title}")
        known_ids.add(norm_id(_id))
        titles.append(title)

    if new_entries:
        today = date.today().isoformat()
        text = text.rstrip("\n") + "\n\n"
        text += (
            "# ---------------------------------------------------------------------------\n"
            f"# Proposed by the weekly PubMed check on {today}. Review before merging:\n"
            "# delete entries that don't belong, or add 'remove: true' to never see them again.\n"
            "# ---------------------------------------------------------------------------\n\n"
        )
        text += "\n".join(new_entries)

    if new_entries or upgraded:
        SOURCES.write_text(text, encoding="utf8")

    lines = ["## Weekly publication check", ""]
    lines += ["New PubMed entries added to `_data/sources.yaml`:", ""] if added else ["No new PubMed entries.", ""]
    lines += [f"- {a}" for a in added] + ([""] if added else [])
    if upgraded:
        lines += ["Preprints switched to their published versions (preprint link kept):", ""]
        lines += [f"- {u}" for u in upgraded] + [""]
    lines += [
        "Please check that each entry belongs on the lab's list, then merge.",
        "Delete unwanted entries in this branch, or add `remove: true` so they are not proposed again.",
    ]
    summary = "\n".join(lines)
    log(summary)
    if summary_file:
        summary_file.write_text(summary + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
