"""IB flavour names (the part between the release and _X_ in a sub-IB tag), read from the imported builds
and from cms-bot's config.map (IBQueue nodes); what each flavour means; its config.map lines."""
from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

# known when the code was written, in the order earlier lists preferred; also used when the database can't be read
KNOWN = ("ASAN", "UBSAN", "CLANG", "CPP23", "CUDART", "DBG", "DEVEL", "EVTGEN3", "G4ADEPT", "G4VECGEOM", "GEANT4", "MULTIARCHSV4",
         "MULTIARCHS", "NONLTO", "PY314", "ROOT642", "ROOT640", "ROOT6", "TF", "ROCK", "HI", "HLT", "HeavyIon", "O2OTest", "ROCM10")
# also ordinary or CMS words: only a flavour when written exactly like this
WRITTEN_AS_IS = frozenset({"HI", "HLT", "TF", "ROCK", "GEANT4"})

# what a name means; config.map has only the build settings, not this
MEANINGS = {
    "ASAN": "AddressSanitizer build (memory-error detection)",
    "UBSAN": "UndefinedBehaviorSanitizer build",
    "DBG": "debug build",
    "NONLTO": "built without link-time optimisation",
    "CLANG": "built with the Clang compiler",
    "DEVEL": "development branch of the externals/toolchain",
    "MULTIARCHS": "micro-architecture build",
    "MULTIARCHSV4": "micro-architecture build targeting x86-64-v4",
    "ROOT6": "built against ROOT's development branch",
    "ROOT640": "built against ROOT 6.40",
    "ROOT642": "built against ROOT 6.42",
    "GEANT4": "Geant4 variant",
    "G4VECGEOM": "Geant4 with VecGeom",
    "G4ADEPT": "Geant4 AdePT variant",
    "CUDART": "CUDA-runtime variant",
    "PY314": "built with Python 3.14",
    "CPP23": "built as C++23",
    "CXXMODULE": "C++-modules build",
    "EVTGEN3": "EvtGen 3 variant",
    "TF": "TensorFlow variant",
    "ROCK": "AMD ROCm (TheRock) variant",
}

REFRESH_S = 600
READ_LIMIT_S = 2.0
_TAG_RE = re.compile(r"^CMSSW_\d+_\d+_([A-Za-z][A-Za-z0-9]{1,19})_X_\d{4}-\d\d-\d\d-\d{4}$")
_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9]{1,19}")

_lock = threading.Lock()
_cache: dict = {"names": KNOWN, "at": None}
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="flavours")


def _read() -> set[str]:
    from neo4j_conn import get_driver
    driver = get_driver()
    try:
        with driver.session() as session:
            found = {m.group(1) for row in session.run("MATCH (ib:IB) RETURN DISTINCT ib.tag AS tag") if (m := _TAG_RE.match(row["tag"] or ""))}
            found |= {row["flavour"] for row in session.run(
                "MATCH (q:IBQueue) WHERE q.flavour IS NOT NULL AND NOT coalesce(q.disabled, false) RETURN DISTINCT q.flavour AS flavour")
                if _NAME_RE.fullmatch(row["flavour"] or "")}
            return found
    finally:
        driver.close()


def _read_queues(names: list[str]) -> list[dict] | None:
    from neo4j_conn import get_driver
    driver = get_driver()
    try:
        with driver.session() as session:
            rows = [dict(r["q"]) for r in session.run("MATCH (q:IBQueue) WHERE q.flavour IN $names RETURN q", names=names)]
            if not rows and not session.run("MATCH (q:IBQueue) RETURN count(q) > 0 AS any").single()["any"]:
                return None   # config.map not imported yet
            return rows
    finally:
        driver.close()


def queues(names: list[str]) -> list[dict] | None:
    """The config.map lines of these flavours; None when config.map can't be read in time or isn't imported."""
    try:
        return _pool.submit(_read_queues, list(names)).result(timeout=READ_LIMIT_S)
    except (FutureTimeout, Exception):
        return None


def names() -> tuple[str, ...]:
    """KNOWN plus every flavour found in the imported build tags, read again every 10 minutes."""
    with _lock:
        if _cache["at"] is not None and time.monotonic() - _cache["at"] < REFRESH_S:
            return _cache["names"]
        _cache["at"] = time.monotonic()
    try:
        found = _pool.submit(_read).result(timeout=READ_LIMIT_S)
    except (FutureTimeout, Exception):
        return _cache["names"]
    new = sorted(found - set(KNOWN), key=str.lower)
    with _lock:
        _cache["names"] = KNOWN + tuple(new)
        return _cache["names"]


def _new_and_word_like(name: str) -> bool:
    return name not in KNOWN and not re.search(r"\d", name) and len(name) < 5


def is_word_like(name: str) -> bool:
    """A name that may be an ordinary word in a question: listed, or a short new name without a digit."""
    return name in WRITTEN_AS_IS or _new_and_word_like(name)


def any_case(leave_out: frozenset = frozenset()) -> tuple[str, ...]:
    """Names for matching in any letter case: no new short names without a digit, and none of leave_out."""
    return tuple(n for n in names() if n not in leave_out and not _new_and_word_like(n))


def _reset() -> None:
    with _lock:
        _cache.update(names=KNOWN, at=None)
