"""Read the A2 protocol, hash inputs and parse source records without changing lexical values."""

import hashlib
import json
from pathlib import Path
import re
import shutil
import time
import urllib.request


ROOT = Path(__file__).resolve().parents[3]
NS = "http://rdf.freebase.com/ns/"
RELATIONS = (
    "common.topic.notable_types", "music.recording.releases", "music.recording.artist",
    "music.recording.engineer", "music.recording.producer", "music.recording.canonical_version",
    "music.recording.song", "music.single.versions", "music.recording.featured_artists",
)
ASSIGNMENT_MODES = dict(zip(RELATIONS, (
    "null", "release_tail", "recording_head", "recording_head", "recording_head",
    "relation_only", "recording_head", "relation_only", "recording_head",
)))
SUPPORTED_RULES = {
    "hops": 2, "direction": "both", "cvt_hop": "schema_semantic", "timezone": "UTC",
    "date_only": "end_of_day", "partial_dates": "period_end",
    "multiple_dates": "earliest_same_semantics", "entity_life_fallback": False,
    "recording_date": "music.recording.date", "release_date": "music.release.release_date",
}


def file_hash(path, deadline=None):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 ** 2), b""):
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("Input verification exhausted the session budget; "
                                   "no incompatible state was resumed")
            digest.update(block)
    return digest.hexdigest()


def value_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False).encode("utf-8")).hexdigest()


def write_json(path, value):
    """Publish JSON with an atomic replacement inside the writable run directory."""
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False)
                         + "\n", encoding="utf-8")
    temporary.replace(path)


def validate_rules(rules):
    if set(rules) != set(SUPPORTED_RULES) | {"timestamp_rules", "type_expansion", "cvt_routes"}:
        raise ValueError("Unknown or missing A2 research-rule fields")
    for key, expected in SUPPORTED_RULES.items():
        if rules.get(key) != expected:
            raise ValueError(f"Unsupported A2 research rule: {key}; update and review the implementation")
    if rules.get("timestamp_rules") != ASSIGNMENT_MODES:
        raise ValueError("Unsupported A2 relation/timestamp rules")
    if rules.get("type_expansion") != "terminal":
        raise ValueError("Unsupported A2 type expansion; the reviewed rule is terminal")
    if not isinstance(rules.get("cvt_routes"), list):
        raise ValueError("Explicit cvt_routes are required, even when the list is empty")
    for route in rules["cvt_routes"]:
        required = {"relation", "entry", "exit", "cvt_type", "from", "to", "mode", "filters"}
        if set(route) != required or route["relation"] not in RELATIONS:
            raise ValueError("Invalid reviewed CVT route")
        if route["mode"] not in ("relation", "event") or not isinstance(route["filters"], dict):
            raise ValueError("Invalid CVT route mode or role filters")
        if not all(isinstance(route[key], str) and route[key]
                   for key in ("entry", "exit", "cvt_type")):
            raise ValueError("CVT paths must name explicit schema properties")
    return rules


def read_protocol(path=ROOT / "knowledge/protocol.md"):
    """Read a machine-readable block only after the authors add it to the protocol."""
    path = Path(path)
    matches = re.findall(r"^```a2-settings\s*\n(.*?)^```\s*$",
                         path.read_text(encoding="utf-8"), re.MULTILINE | re.DOTALL)
    if len(matches) != 1:
        raise ValueError("Protocol must contain one reviewed ```a2-settings JSON block; "
                         "the current draft does not authorize an A2 production configuration")
    settings = json.loads(matches[0])
    if settings.get("version") != 1 or settings.get("review_status") not in ("pending", "reviewed"):
        raise ValueError("Unsupported A2 settings version or review status")
    validate_rules(settings["rules"])
    for name in ("dump", "mapping"):
        source = settings["sources"][name]
        if (not isinstance(source.get("url"), str) or not source["url"]
                or not isinstance(source.get("revision"), str) or not source["revision"]):
            raise ValueError(f"Missing {name} source URL or revision")
        if not re.fullmatch(r"[0-9a-f]{64}", source.get("sha256", "")):
            raise ValueError(f"Missing or invalid {name} SHA-256")
        if source["revision"].startswith("sha256:") and source["revision"] != "sha256:" + source["sha256"]:
            raise ValueError(f"{name} content revision does not match its SHA-256")
        if "bytes" in source and (type(source["bytes"]) is not int or source["bytes"] <= 0):
            raise ValueError(f"Invalid {name} source byte size")
    settings["protocol_sha256"] = file_hash(path)
    settings["rules_sha256"] = value_hash(settings["rules"])
    return settings


def download_sources(settings, directory, *, deadline=None, reserve_bytes=0):
    """Fetch original source bytes to scratch; extraction still verifies them independently."""
    directory = Path(directory).resolve()
    if directory.is_relative_to(Path("/kaggle/working").resolve()):
        raise ValueError("Original sources must stay outside saved Notebook Output")
    directory.mkdir(parents=True, exist_ok=True)
    paths = {}
    filenames = {"dump": "freebase-rdf-latest.gz", "mapping": "lastfm-links-recbole.zip"}
    for name, filename in filenames.items():
        source = settings["sources"][name]
        folder = directory / source["sha256"]
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / filename
        if path.exists():
            if file_hash(path, deadline=deadline) != source["sha256"]:
                raise ValueError(f"Cached {name} checksum mismatch; preserve it and choose a fresh scratch directory")
            paths[name] = path
            continue
        url = source["url"]
        drive = re.fullmatch(r"https://drive\.google\.com/file/d/([^/]+)/view", url)
        if drive:
            url = f"https://drive.usercontent.google.com/download?id={drive[1]}&export=download&confirm=t"
        request = urllib.request.Request(url, headers={"Accept-Encoding": "identity"})
        temporary = path.with_suffix(path.suffix + ".download")
        try:
            with urllib.request.urlopen(request, timeout=60) as response, temporary.open("wb") as stream:
                length = response.headers.get("Content-Length")
                expected_size = source.get("bytes")
                if expected_size and length and int(length) != expected_size:
                    raise ValueError(f"{name} download size differs from protocol")
                required = expected_size or (int(length) if length else None)
                if required is None:
                    raise ValueError(f"{name} download needs a known size for disk admission")
                if shutil.disk_usage(directory).free < required + reserve_bytes:
                    raise ValueError(f"Insufficient scratch disk for original {name} plus processing reserve")
                digest, size = hashlib.sha256(), 0
                last_log = time.monotonic()
                while True:
                    if deadline is not None and time.monotonic() >= deadline:
                        raise TimeoutError("Source download exhausted the session processing budget")
                    block = response.read(1024 ** 2)
                    if not block:
                        break
                    if size + len(block) > required:
                        raise ValueError(f"{name} download exceeded its declared size")
                    if shutil.disk_usage(directory).free < len(block) + reserve_bytes:
                        raise ValueError(f"Scratch disk reserve reached during {name} download")
                    stream.write(block)
                    digest.update(block)
                    size += len(block)
                    if time.monotonic() - last_log >= 30:
                        print(f"Downloading original {name}: {size:,}/{required:,} bytes", flush=True)
                        last_log = time.monotonic()
                if size != required or digest.hexdigest() != source["sha256"]:
                    raise ValueError(f"{name} download size/checksum mismatch")
            temporary.replace(path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        paths[name] = path
    return paths


def normalize_mid(value):
    value = value.strip()
    if value.startswith(NS):
        value = value[len(NS):]
    if re.fullmatch(r"/[mg]/[a-z0-9_]+", value):
        value = value[1:].replace("/", ".", 1)
    if not re.fullmatch(r"[mg]\.[a-z0-9_]+", value):
        raise ValueError("Invalid Freebase MID")
    return NS + value


# Parse individual RDF records without normalizing dates.
IRI = r'<([^<>"{}|^`\x00-\x20]*)>'
NODE = rf'(?:{IRI}|(_:[A-Za-z0-9_][A-Za-z0-9_.-]*))'
LITERAL_TERM = (r'"((?:[^"\\\r\n]|\\.)*)"(?:@([A-Za-z]+(?:-[A-Za-z0-9]+)*)|\^\^'
                + IRI + r')?')
BARE_TERM = r'(?:true|false|[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)'
LITERAL = re.compile(rf'^{LITERAL_TERM}$')
BARE = re.compile(rf'{BARE_TERM}$')
OBJECT = rf'(?:{LITERAL_TERM}|{NODE}|{BARE_TERM})'
# Match a complete object before recognizing a terminator or trailing comment.
RECORD = re.compile(rf'^\s*{NODE}\s+{IRI}\s+({OBJECT})\s*\.\s*(?:#.*)?$')
ESCAPES = {"t": "\t", "b": "\b", "n": "\n", "r": "\r", "f": "\f",
           '"': '"', "'": "'", "\\": "\\"}


def unescape(value, iri=False):
    def replace(match):
        token = match.group(1)
        if token[0] in ("u", "U"):
            expected = 5 if token[0] == "u" else 9
            if len(token) != expected:
                raise ValueError("Invalid Unicode escape")
            number = int(token[1:], 16)
            if number > 0x10FFFF or 0xD800 <= number <= 0xDFFF:
                raise ValueError("Invalid Unicode code point")
            return chr(number)
        if iri or token not in ESCAPES:
            raise ValueError("Invalid RDF escape")
        return ESCAPES[token]

    return re.sub(r"\\(u[0-9A-Fa-f]{4}|U[0-9A-Fa-f]{8}|.)", replace, value)


def parse_record(raw):
    """Return RDF terms or a classified error; never normalize literal dates."""
    try:
        text = raw.decode("utf-8").rstrip("\r\n")
    except UnicodeDecodeError:
        return None, "invalid_utf8"
    if not text.strip() or text.lstrip().startswith("#"):
        return None, "non_record"
    match = RECORD.fullmatch(text)
    if not match:
        return None, "invalid_rdf"
    try:
        subject = unescape(match[1], True) if match[1] is not None else match[2]
        predicate = unescape(match[3], True)
        token = match[4]
        literal = LITERAL.fullmatch(token)
        resource = re.fullmatch(NODE, token)
        if literal:
            value = unescape(literal[1])
            if any(ord(char) < 32 for char in literal[1]):
                raise ValueError("Unescaped control character")
            return (subject, predicate, value, "literal", literal[3] or "", literal[2] or ""), None
        if resource:
            value = unescape(resource[1], True) if resource[1] is not None else resource[2]
            return (subject, predicate, value, "resource", "", ""), None
        if BARE.fullmatch(token):
            return (subject, predicate, token, "bare", "", ""), None
    except (ValueError, OverflowError):
        pass
    return None, "invalid_rdf"
