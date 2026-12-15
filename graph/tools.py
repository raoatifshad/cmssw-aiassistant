"""Cypher query tools for the CMSSW knowledge graph.

These are the functions the LLM calls (via the tool-calling protocol) to
answer questions. Each one runs a Cypher query against Neo4j and returns
structured results. Read-only — no MERGE/CREATE/DELETE/SET in any query
the LLM can trigger.

Two kinds, same rationale as the old SQL system:
  - Named tools for common questions (fast, predictable)
  - A general query_graph tool for everything else (the model writes Cypher)
"""
import copy
import functools
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from neo4j_conn import get_driver  # noqa: E402

GRAPH_SCHEMA = """
NODES:
    (:IB {ib_key, tag, release, arch, parent_tag, variant, build_status, comp_warnings, ignored_warnings, addon_status,
          is_prod_arch, build_kind, cmsdist_base, relvals_done, tested, fwlite_status, qa_status, invalid_includes_status,
          is_relval_default, is_unittest_default})
      -- build_status is 'passed', 'warning' (built, with compilation warnings) or 'error'. Whether a build had compilation warnings is build_status='warning': a warnings count of 0 doesn't mean none. Use build_status_list(status='warning').
      -- As on the IB dashboard (the cms-sw.github.io IB page, read from the same files):
         is_prod_arch=true: the production architecture of that IB (the dashboard shows it all green). One per IB; each IB keeps
         its own, so old IBs keep theirs. "default architecture" and "production architecture" both mean this.
         build_kind 'full': the externals (cmsdist) were built for this IB on this architecture; 'patch' (the dashboard's yellow
         tools icon): only CMSSW was rebuilt, on the externals of the earlier IB cmsdist_base. null: not known.
         relvals_done=false: the RelVals are still running (the dashboard's '*'), so their failures are "so far"; null: not known.
         addon_status, fwlite_status, qa_status (the Q/A row), invalid_includes_status: 'passed', 'failed' or 'error'; null: not run.
         tested=true: one of the IB's tested architectures.
         is_relval_default / is_unittest_default do NOT mean default or production: the architecture has RelVal / unit-test
         results (cms-sw.github.io's list of them). Use is_prod_arch for default/production.
      -- The default IB (the dashboard's DEFAULT column) is the newest primary IB (variant null) of the default release
         (ReleaseQueue.is_default_release). The other columns (CLANG, ROOT6, ...) are its flavours: sub-IBs with a variant.
  (:Package {name})
  (:Warning {hash, file, line, message, flag, count, package})
  (:SourceFile {path})
  (:Checker {name})           — e.g. 'threadsafety.ConstCast', 'cms.FunctionChecker'
    (:PR {repo, number, title, body, merged_at, github_state, github_created_at, github_updated_at, release, changed_files, additions, deletions, sha, labels, patch_status, patch_files})
      -- patch_status 'ok': the PR's files are known (TOUCHED_FILE edges, patch_files = how many); 'unavailable' (about 7,200 PRs, many recent): the backup saved an error page, so its files are UNKNOWN, never zero or "no files"; unset: not imported (all cmsdist PRs). Use pr_files and prs_touching_path for file questions
      -- github_state is 'open' or 'closed'; open PRs have no merged_at, and most PR questions about "open" use github_state
      -- release is written two ways: 'CMSSW_15_0' (from the IB pages) or 'CMSSW_15_0_X' (the GitHub milestone; old ones 'Next CMSSW_8_1_X'): to filter one series use p.release IN ['CMSSW_15_0', 'CMSSW_15_0_X'], never one form only
    (:Issue {issue_key, repo, number, title, body, state, github_url, created_at, updated_at, closed_at, labels})
      -- PRs and Issues share one number space in cmssw: a bare number ('52323') may be either. If no PR has it, look for an Issue before saying it isn't imported
    (:GitHubComment {key, body, created_at, updated_at, author, source_id})
      -- the GitHub backup keeps only the first 100 comments of a thread: an item with 100 (or more) imported comments may have more on GitHub, so never state its total or its last/newest comment as fact; say it may have more
    (:Label {key, name, repo})
  (:Author {name})
    (:RelVal {key, ib_key, ib_tag, arch, workflow_id, name, status, errors, warnings, exitcode, known_error, known_error_message})
        — status is 'FAILED', 'PASSED' or 'DAS_ERROR' (a step could not get its input
        files from DAS, so nothing ran: an input-data problem, not a code failure, and
        kept apart from FAILED here; the IB dashboard itself counts it as failed)
        known_error=true: a failure marked as known (known_error_message says why); the dashboard leaves it out of its count.
        One RelVal is one workflow; count workflows, not steps.
    (:RelValException {key, ib_key, ib_tag, arch, workflow_id, step, category, message, context, text, source_url})
    (:ExitCode {code, name}) — static CMSSW exit-code table, e.g. 16640 -> 'OtherCMS'; not IB-scoped
    (:WorkflowCommand {workflow_id, step, workflow_step, arch, tag, command_hash})
        — the command one RelVal step ran, as a hash only (the command text is not imported): the same hash in two
        IBs means the same command; a different hash means the command changed.
    (:Concept {concept_id, question, definition, source_feedback_id, verification_method,
        status, expires_at, last_revalidated_at, created_at})
        — a correction that passed the same graph-evidence verification gate as an
        accepted UserFeedback row, stored as a durable fact. status is 'active' or
        'revoked'; an active Concept is periodically re-verified against current graph
        facts before expires_at (see ingestion/revalidate_feedback.py) and revoked if it
        no longer holds -- never trusted indefinitely from a single automated check, and
        never promoted by user agreement alone.
    (:AlertRule {rule_id, name, rule_type, params, threshold, channel, owner, active, created_at})
    (:ShiftSummary {key, previous_tag, latest_tag, release, markdown, generated_at})
        — a cached virtual-shifter digest for one (previous_tag, latest_tag) pair,
        generated by generate_shift_summary() (server/api_server.py) and produced on
        a schedule by ingestion/generate_shift_summaries.py. markdown already carries
        every relevance-only caveat inline; do not re-summarize it as causal.
    (:UnitTest {key, ib_key, ib_tag, arch, name, status, errors, ok})
    (:DocChunk {id, source_id, source_path, heading, text, chunk_index})
        — a chunk of static CMSSW/CMSSDT shifter documentation (Jenkins job
        runbooks, release-cycle procedures), ingested once from a local
        clone of cms-sw/cmssdt-wiki and cmsrepo's own top-level docs, never
        fetched live. Background/procedural knowledge, not a fact about any
        specific IB -- searched via search_shifter_docs(), never query_graph
        directly (it's indexed by a fulltext index, not a property match).
    (:IBQueue {id, queue, series, flavour, arch, cmsdist_tag, release_branch, build_opts, build_day,
               build_hour, additional_tests, disabled, ib_only, no_ib, source_commit})
        — one line of cms-bot's config.map: how an IB queue is configured (flavour is null for
        the primary queue; build_day 0 = Sunday). Configuration, not results.
    (:ImportState {source_id, content_hash, source_type, source_path, last_ingested_at})
    (:QARun {key, ib_key, ib_tag, arch, files, truncated, findings, scanned_at}) — the QA logs of one IB and architecture
        (files = which QA logs were read, truncated = cut at 64 KB; findings = how many QAFinding). No QARun = not imported;
        dupDict is only known when all three dupDict-*.log files are in files.
    (:QAFinding {check, part, file, name, items, signature, ib_tag, arch}) — one QA problem: check 'dupDict'
        (part 'duplicate plugins' / 'duplicate dictionaries' / 'lost dictionary definitions'; the IB's qa_status)
        or 'pyConfigs'; name = the plugin or class, items = the libraries / classes_def.xml files it is in.
    (:TestLogRun {key, ib_key, ib_tag, arch, suite, run_variant, queue, server_path, total, passed,
        failed, other, passed_tests, failed_tests, other_tests, failed_details, scanned_at, scanner_version, zip_size,
        jobs_done, jobs_total, complete, closed, not_scanned})
        — one scanned test-log zip of one IB: suite is 'unit' (unitTestLogs.zip), 'addon'
        (addOnTests.zip) or 'relval' (pyRelValMatrixLogs.zip); run_variant is '' or e.g.
        'gpu/nvidia_t4', 'other/rntuple' (NOT the same as IB.variant). passed_tests etc. are
        lists of names: unit 'Package/Sub/testName', addon 'test:stepN', relval workflow
        folder '<number>_<name>'. Statuses come from the logs themselves. RelVal runs only:
        jobs_done of jobs_total RelVal jobs reported back; complete=false means jobs are missing
        (closed=false: still running; closed=true: cms-bot stopped waiting after 10 hours), so
        their workflows are unknown (not clean); null = not known. not_scanned lists
        'workflow:stepN' that ran but whose log was not scanned (unknown, not clean).
    (:LogProblem {key, ib_key, ib_tag, arch, suite, run_variant, kind, category, severity, origin,
        serious, summary, message, text, truncated, evidence, signature, signature_id, count, owners, owner_statuses,
        in_passed, in_failed, intentional_hint, example_member, example_line, server_path,
        modules, producers, names, context_keys, contexts})
        — one distinct problem found in one zip's logs. evidence is one example block;
        modules ("Type/'label'"), producers (module types, cfi plugin names, source types),
        names (every specific name), context_keys ("<category>|<producer>") and contexts
        (normalized "[N] ..." lines) come from every occurrence in that zip. kind: fatal_exception, sanitizer,
        ubsan, crash, assertion, uncaught_exception, python_traceback, infrastructure_error
        (serious=true), message_logger (grouped %MSG-w/e), generic_error_line. owners lists
        every test/workflow(:stepN) that hit it, owner_statuses their status (parallel list);
        in_passed=true means it appeared in a test the dashboard shows as PASSED. origin:
        cmssw, infrastructure or unclassified. server_path is the zip on cmssdt9-02,
        which deletes it after ~1 week. intentional_hint is text from the log near the
        problem suggesting it is deliberate -- a hint only, never proof.
        Full-text index logProblemText on [summary, text] for pasted exceptions.
    (:ProblemSignature {signature_id, kind, category, signature, summary, first_seen_tag,
        first_seen_when, last_seen_tag, last_seen_when})
        — the same normalized problem across all IBs (when = 'YYYY-MM-DD-HHMM' from the tag).
    (:ProblemFirstSeen {key, suite, series, owner, signature_id, first_seen_tag, first_seen_when, arch, tag})
        — first IB in which a serious problem or generic error line appeared for one test, per
        release series (e.g. CMSSW_20_1; sub-IBs share their series).
    (:IBSummary {tag, release_queue, prod_arch, hlt_tests, crab_tests, check_headers, dqm_tests, flawfinder, lizard,
        profiling, ubsan_logs, clang_analyzer, class_versions, static_checks, hlt_p2_timing, vtune, reco_event_loop,
        piechart, and <each of these>_arch})
        — the IB dashboard's results given per IB tag, not per architecture (HLT, Crab, static analysis, run-time
        analysis, ...). Values as on the dashboard: 'passed', 'error' (failed), 'warning', 'inprogress' (still running),
        'found' (a report exists, to open on the IB page), 'not-found' (no result). <name>_arch is the architecture it
        ran on when the source says so, else null: never guess one.
    (:ExtraTestRun {key, tag, arch, kind, device, status, done, failed, known_failed, passed})
        — a GPU or RNTuple run as the IB summary reports it: kind 'gpu_unit_tests', 'gpu_relvals' or 'rntuple_relvals';
        device is the GPU card (e.g. 'nvidia_t4') or 'rntuple'; tag is the flavour that ran it (e.g. a ROCM10 sub-IB).
        done=false: still running. Counts as the summary gives them (per-workflow GPU/RNTuple results are not imported).
    (:ReleaseQueue {name, flavours, prod_arch, is_default_release})
        — a release (e.g. 'CMSSW_20_1_X'), its flavours (the sub-IB queues the dashboard shows as columns, the release
        itself = DEFAULT) and its production architecture today. is_default_release=true: the dashboard's default release.

EDGES:
  (IB)-[:REPORTED]->(Warning)
  (IB)-[:HAS_WARNING_IN]->(Package)
  (Warning)-[:IN_PACKAGE]->(Package)
  (Warning)-[:IN_FILE]->(SourceFile)
  (Warning)-[:CHECKED_BY]->(Checker)
  (Package)-[:CONTAINS]->(SourceFile)
  (SourceFile)-[:FLAGGED_BY]->(Checker)
  (IB)-[:RAN_RELVAL]->(RelVal)
  (IB)-[:RAN_UNITTEST]->(UnitTest)
  (RelVal)-[:USED_COMMAND]->(WorkflowCommand)
  (UnitTest)-[:IN_PACKAGE]->(Package)
  (IB)-[:HAS_TEST_LOG]->(TestLogRun)
  (IB)-[:HAS_QA_RUN]->(QARun)-[:HAS_QA_FINDING]->(QAFinding)
  (TestLogRun)-[:HAS_PROBLEM]->(LogProblem)
  (LogProblem)-[:HAS_SIGNATURE]->(ProblemSignature)
  // PR.additions, deletions and changed_files exist only on PRs from the dashboard's files, so most have none: say how many of the PRs a "biggest" covers
  (PR)-[:AUTHORED_BY]->(Author)  // who opened it on GitHub: cmsbuild is a bot and ghost a deleted account, so use pr_origin to say who is behind one of those
    (Issue)-[:AUTHORED_BY]->(Author)
    ((PR|Issue))-[:HAS_COMMENT]->(GitHubComment)
    ((PR|Issue))-[:HAS_LABEL]->(Label)
    ((PR|Issue))-[:REFERENCES {source:'github_body'}]->((PR|Issue))
    (GitHubComment)-[:REFERENCES {source:'github_comment'}]->((PR|Issue))
    (PR)-[:FIXES {source:'pr_body'|'issue_comment', evidence}]->(Issue)  -- the text names this PR as the fix (evidence = the sentence); only a proposed fix while PR.merged_at is null
    (PR)-[:INTRODUCED {source:'issue_comment', evidence}]->(Issue)  -- an issue comment names this PR as the origin
    (PR)-[:BACKPORT_OF {source:'pr_body', evidence}]->(PR)
    (PR)-[:MERGED_BEFORE]->(IB)
        — this PR was newly merged as of this IB build (the same "recently merged"
        list the CMSSDT dashboard shows per tag). Sourced from cms-sw.github.io's
        merged_prs_summary.json (ingest_merged_prs); a PR only attaches if it's
        already imported and the target tag matches an already-imported IB.
    (PR {repo:'cmsdist'})-[:CMSDIST_MERGED_BEFORE {author_login}]->(IB)
        — an externals (cmsdist) change new in this IB on this architecture (e.g. "Update PyTorch to 2.15.0"); per
        architecture, because a patch IB reuses older externals. MERGED_BEFORE is cmssw only.
    (IBSummary)-[:COVERS]->(IB)  -- the summary of that tag covers each of its architectures
    (IB)-[:RAN_EXTRA_TEST]->(ExtraTestRun)
    (PR)-[:TOUCHED_FILE {evidence:'github_patch'}]->(SourceFile)
        -- the file is in one of the PR's commits (from its patch; SourceFile.path 'src/<Package>/<Sub>/...'; 836,000 edges, query by
        a path or path prefix, never by scanning every PR). Relevance evidence only, never proof a PR caused or fixed anything
    (PR)-[:CHANGED_FILE {evidence:'github_changed_file'}]->(SourceFile)  -- almost never set: for which files a PR changed use TOUCHED_FILE
    (PR)-[:MATCHES_WARNING {evidence:'changed_file'}]->(Warning)

MATCHES_WARNING means a PR changed the warning's source file. It is a
potential attribution signal, not proof that the PR introduced the warning.
CHANGED_FILE and PR title matches are weaker discovery signals when no warning
edge is available; callers receive their evidence types explicitly.
PR descriptions are searchable as pr_description evidence.
GitHub REFERENCES edges represent an explicit #number or CMSSW GitHub URL in a
body or comment. They do not establish causality, a dependency, or a fix.
UnitTest results are package-level aggregates. A PR test-file match in a failed
package is evidence of relevance, not a failure for a specific test name.
An IB with no variant is a primary run. An IB with a variant (for example,
NONLTO or CLANG) is a sub-IB whose parent_tag identifies its primary run.
RelValException category/message/context come from EDM Fatal Exception text
in a cms-bot es-cmssw-exceptions.py Elasticsearch export (--es-exceptions-json;
the CMSSDT logreader itself requires CERN SSO, so exceptions are sourced from
ES instead). An exception only exists here if both its RelVal and its
release/architecture/workflow were present in that export -- coverage is
whatever the export covered, not automatically comprehensive. source_url
points at the run's log file with no line-range anchor, since ES stores a
structured field, not a byte offset into a real file.
RelValException has NO relationship to RelVal or IB -- match it directly by
its own ib_tag/arch/workflow_id properties (e.g. MATCH (e:RelValException
{workflow_id:$id}) WHERE e.ib_tag = $tag). A query that instead tries to
traverse from RelVal or IB to reach a RelValException will silently return
zero rows no matter how much real exception data is imported.
"""

MAX_ROWS = 100
_WRITE_KEYWORDS = re.compile(
    r"\b(MERGE|CREATE|DELETE|SET|REMOVE|DROP|DETACH|CALL\s+db\.)\b", re.IGNORECASE
)


def _enforce_read_only(cypher: str):
    if _WRITE_KEYWORDS.search(cypher):
        raise ValueError("Only read queries (MATCH/RETURN) are allowed.")


def _run_query(cypher: str, params: dict | None = None) -> list[dict]:
    _enforce_read_only(cypher)
    driver = get_driver()
    try:
        with driver.session() as s:
            result = s.run(cypher, params or {})
            records = [dict(r) for r in result]
            return records[:MAX_ROWS]
    finally:
        driver.close()


# ── Named tools ──────────────────────────────────────────────────────

def get_graph_schema() -> str:
    """Return the knowledge graph schema (node labels, properties, edge types).
    Call this before writing Cypher for query_graph."""
    return GRAPH_SCHEMA


def get_database_overview() -> dict:
    """Return live graph coverage, including node counts and newest RelVal IB records."""
    node_counts = _run_query(
        "MATCH (node) UNWIND labels(node) AS label "
        "RETURN label, count(*) AS count ORDER BY label"
    )
    latest_relval_records = _run_query(
        "MATCH (ib:IB)-[:RAN_RELVAL]->(relval:RelVal) "
        "WITH ib, count(relval) AS relval_total "
        "RETURN ib.tag AS tag, ib.parent_tag AS parent_tag, ib.arch AS arch, relval_total "
        "ORDER BY right(ib.tag, 15) DESC, tag, arch LIMIT 20"
    )
    architectures = _run_query(
        "MATCH (ib:IB)-[:RAN_RELVAL]->(:RelVal) "
        "RETURN DISTINCT ib.arch AS arch ORDER BY arch"
    )
    return {
        "node_counts": {row["label"]: row["count"] for row in node_counts},
        "latest_relval_records": latest_relval_records,
        "relval_architectures": [row["arch"] for row in architectures],
        "limits": {
            "relval_errors": "aggregate workflow counters, not detailed diagnostics",
            "unit_tests": "package aggregates, not individual test-case results",
            "github_evidence": "local textual or provenance evidence only; not causality",
        },
    }


_IB_TAG_SORT_PATTERN = re.compile(
    r"^CMSSW_(\d+)_(\d+)(?:_.+)?_X_(\d{4}-\d{2}-\d{2}-\d{4})$"
)


def _ib_sort_key(tag: str) -> tuple:
    """Rank by release series (major, minor) first, then by build timestamp.

    A higher release series (e.g. 20_1) is "later" than a lower one (e.g. 20_0)
    even if that series' most recent build is older in wall-clock time — this
    matches how the IB dashboard orders releases.
    """
    match = _IB_TAG_SORT_PATTERN.match(tag)
    if not match:
        return (-1, -1, tag)
    major, minor, timestamp = match.groups()
    return (int(major), int(minor), timestamp)


def list_ib_tags(release: str | None = None, arch: str | None = None, limit: int = 20) -> list[dict]:
    """List known IB tags, most recent release series first, newest build within a series first."""
    limit = min(limit, MAX_ROWS)
    # any spelling of a release: an exact match on "17_1" found nothing and the model reported "no CMSSW_17_1 data at all" (found 2026-11-05)
    series = re.search(r"(\d+)[._](\d+)", str(release or ""))
    prefix = f"CMSSW_{series.group(1)}_{series.group(2)}_" if series else None
    cypher = (
        "MATCH (ib:IB) WHERE ($rel IS NULL OR ib.release = $rel OR ib.tag STARTS WITH $prefix) "
        "AND ($arch IS NULL OR ib.arch CONTAINS $arch) "
        "RETURN ib.tag AS tag, ib.arch AS arch, ib.release AS release"
    )
    # Fetch unsliced: _run_query truncates to MAX_ROWS before we can sort, which
    # would drop the actual top entries when there are more IBs than MAX_ROWS.
    driver = get_driver()
    try:
        with driver.session() as s:
            rows = [dict(r) for r in s.run(cypher, {"rel": release, "prefix": prefix, "arch": arch})]
    finally:
        driver.close()
    # same series and time: the primary IB first, or the LLM reports a sub-IB as "the latest IB" (found 2026-11-04: CLANG, by alphabet)
    rows.sort(key=lambda row: (_ib_sort_key(row["tag"]), "_X_" in row["tag"] and bool(re.match(r"CMSSW_\d+_\d+_X_", row["tag"]))), reverse=True)
    return rows[:limit]


_CONCEPT_STOPWORDS = {
    "what", "this", "that", "have", "does", "with", "from", "about", "which",
    "there", "would", "could", "should", "your", "when", "where", "will",
}


def search_concepts(question: str, limit: int = 5) -> list[dict]:
    """Search stored expert-corrected facts (:Concept) for ones relevant to a
    question. These are corrections that already passed the same verification
    gate as an accepted UserFeedback row -- durable graph facts, not just
    conversation history."""
    limit = min(limit, MAX_ROWS)
    terms = [
        word for word in re.findall(r"[A-Za-z][A-Za-z0-9_]{3,}", question)
        if word.lower() not in _CONCEPT_STOPWORDS
    ]
    if not terms:
        return []
    return _run_query(
        "MATCH (c:Concept) WHERE coalesce(c.status, 'active') = 'active' "
        "WITH c, [term IN $terms WHERE toLower(c.question) CONTAINS toLower(term) "
        "OR toLower(c.definition) CONTAINS toLower(term)] AS matched_terms "
        "WHERE size(matched_terms) > 0 "
        "RETURN c.question AS question, c.definition AS definition, "
        "size(matched_terms) AS match_count "
        "ORDER BY match_count DESC, c.created_at DESC LIMIT $limit",
        {"terms": terms, "limit": limit},
    )


def get_relval_recurrence(workflow_id: str, name: str | None = None) -> dict:
    """How often has this workflow failed across every imported IB, not just
    the one currently being discussed? Computed at query time from data
    already ingested -- no scheduled job needed, always current.

    A workflow_id is not a stable identity across CMSSW eras -- the same
    number can be reassigned to a physically different workflow (a different
    step composition, hence a different relval.name) when a later release
    series' matrix changes what runs in that slot. Found live: workflow_id
    "537.0" has 237 occurrences named "DYToLL012Jets_5FS_..." and a separate
    5 occurrences named "DYToLL012Jets_5FS_...+...+HARVESTGEN" from an
    unrelated, much older era. A naive `RETURN relval.name, count(relval),
    ...` with no explicit GROUP BY implicitly groups by every non-aggregated
    column including `name`, so it silently produces one row per distinct
    name and reading the first row (the old behavior here) picked between
    two unrelated workflows arbitrarily -- observed switching which one won
    across a plain database restart, with no code change at all. Scoped
    instead to the single most recent occurrence's name, so the answer is
    always about the workflow slot as it exists in current data, never an
    unpredictable blend of two workflows that happen to share a number.

    failed_records (each {"tag", "arch", "variant"}, "primary" for a non-sub-IB
    build) is sorted by _ib_sort_key (release series, then build timestamp)
    rather than a flat ib.tag string sort -- a sub-IB's tag (e.g.
    CMSSW_20_1_UBSAN_X_...) always sorts alphabetically BEFORE its primary's
    tag (CMSSW_20_1_X_...) purely because every variant name starts with a
    letter earlier than "X", regardless of actual date. A flat tag-string
    sort therefore systematically crowds every sub-IB failure out of a
    count-capped "most recent" list whenever the primary alone has enough
    failing architectures to fill the cap. Found live, workflow 537.0: real
    UBSAN/ROOT6 sub-IB failures existed in the graph but never appeared in
    the old flat top-10, which showed only primary-build duplicates (the
    same tag repeated once per failing architecture) with no way to tell
    them apart either -- variant/arch are now explicit per record instead of
    a bare, ambiguous tag string. failed_tags (bare tag strings, same
    corrected order) is kept for existing callers that only need the tag.

    Fetches every raw (name, status, known_error, tag, arch, variant) row
    directly (not via _run_query, whose MAX_ROWS row-count cap would
    otherwise truncate a heavily-recurring workflow's row set before this
    function can even determine which name is current) -- same bypass
    pattern get_failing_relvals/list_ib_tags already use, for the same
    reason.

    known_error=true rows (e.g. "Architecture incompatibility, GridPacks
    were built for x86_64" on an aarch64 architecture) are excluded from
    failed_appearances/failed_records, same as get_failing_relvals and every
    other failing-RelVal count in this codebase -- they represent a known,
    benign environmental limitation, not a real regression, matching the
    real CMSDT dashboard's own exclusion (see the "known_error RelVal
    exclusion" note elsewhere in this file). Found live: workflow 537.0's
    entire ROOT6 sub-IB failure history on el9_aarch64_gcc14 was
    known_error=true (GridPacks only built for x86_64) -- before this
    exclusion, a "recurring failure" answer misrepresented a well-understood
    architecture limitation as an unresolved regression, and it crowded a
    genuine ASAN/UBSAN sub-IB failure out of the capped list. total_appearances
    still counts every run regardless of known_error (failed + passed +
    known_error == total, same invariant used everywhere else);
    known_error_appearances is reported separately within the current name's
    scope so nothing is silently dropped without acknowledgment."""
    driver = get_driver()
    try:
        with driver.session() as s:
            rows = [dict(r) for r in s.run(
                "MATCH (ib:IB)-[:RAN_RELVAL]->(relval:RelVal {workflow_id:$workflow_id}) "
                "RETURN relval.name AS name, relval.status AS status, "
                "coalesce(relval.known_error, false) AS known_error, relval.exitcode AS exitcode, "
                "ib.tag AS tag, ib.arch AS arch, coalesce(ib.variant, 'primary') AS variant",
                {"workflow_id": workflow_id},
            )]
    finally:
        driver.close()
    if not rows:
        return {"workflow_id": workflow_id, "total_appearances": 0}
    # name: the workflow as the caller shows it. Found 2026-11-11 (item R3): 29751.85 is "...2026D110_hi" in 14_1 (failing now) and "...Run4D110_hi" in 20_1
    # (newest, passing), so "History: failed in 0 of 31" sat under a table of failures of the 14_1 one
    current_name = name if name and any(r["name"] == name for r in rows) else max(rows, key=lambda r: _ib_sort_key(r["tag"]))["name"]
    current = [r for r in rows if r["name"] == current_name]
    genuine_failures = [r for r in current if r["status"] == "FAILED" and not r["known_error"]]
    known_error_failures = [r for r in current if r["status"] == "FAILED" and r["known_error"]]
    das_errors = [r for r in current if r["status"] == "DAS_ERROR"]
    failed_records = sorted(genuine_failures, key=lambda r: _ib_sort_key(r["tag"]), reverse=True)[:10]
    return {
        "workflow_id": workflow_id,
        "name": current_name,
        "total_appearances": len(current),
        "failed_appearances": len(genuine_failures),
        "known_error_appearances": len(known_error_failures),
        "das_error_appearances": len(das_errors),
        "failed_records": [
            {"tag": r["tag"], "arch": r["arch"], "variant": r["variant"]} for r in failed_records
        ],
        "failed_tags": [r["tag"] for r in failed_records],
        # every genuine failure (uncapped), with exit code: the shift digest counts prior
        # failures within one (variant, arch) track, which the top-10 above can miss
        "failure_history": [
            {"tag": r["tag"], "arch": r["arch"], "variant": r["variant"], "exitcode": r.get("exitcode")}
            for r in sorted(genuine_failures, key=lambda r: _ib_sort_key(r["tag"]), reverse=True)
        ],
    }


def diff_warnings(before_tag: str, after_tag: str, arch: str, limit: int = 10) -> dict:
    """Diff Warning nodes between two IB(tag, arch) pairs by content hash.
    Returns {"new": [...], "resolved": [...], "changed": [...]}, each row
    capped at `limit` -- the same three Cypher shapes
    _clang_warning_comparison_answer used inline, extracted so the shift-
    summary generator can reuse them without re-deriving the Cypher."""
    limit = min(limit, MAX_ROWS)
    new = _run_query(
        "MATCH (after:IB {tag:$after_tag, arch:$arch})-[:REPORTED]->(warning:Warning) "
        "WHERE NOT EXISTS { "
        "  MATCH (:IB {tag:$before_tag, arch:$arch})-[:REPORTED]->(:Warning {hash:warning.hash}) "
        "} "
        "RETURN warning.file AS file, warning.line AS line, warning.flag AS flag, "
        "warning.message AS message, warning.count AS occurrences "
        "ORDER BY occurrences DESC, file, line LIMIT $limit",
        {"before_tag": before_tag, "after_tag": after_tag, "arch": arch, "limit": limit},
    )
    resolved = _run_query(
        "MATCH (before:IB {tag:$before_tag, arch:$arch})-[:REPORTED]->(warning:Warning) "
        "WHERE NOT EXISTS { "
        "  MATCH (:IB {tag:$after_tag, arch:$arch})-[:REPORTED]->(:Warning {hash:warning.hash}) "
        "} "
        "RETURN warning.file AS file, warning.line AS line, warning.flag AS flag, "
        "warning.message AS message, warning.count AS occurrences "
        "ORDER BY occurrences DESC, file, line LIMIT $limit",
        {"before_tag": before_tag, "after_tag": after_tag, "arch": arch, "limit": limit},
    )
    changed = _run_query(
        "MATCH (before:IB {tag:$before_tag, arch:$arch})-[:REPORTED]->(before_warning:Warning) "
        "MATCH (after:IB {tag:$after_tag, arch:$arch})-[:REPORTED]->(after_warning:Warning) "
        "WHERE before_warning.hash = after_warning.hash AND before_warning.count <> after_warning.count "
        "RETURN after_warning.file AS file, after_warning.line AS line, after_warning.flag AS flag, "
        "after_warning.message AS message, before_warning.count AS before_count, "
        "after_warning.count AS after_count "
        "ORDER BY abs(after_warning.count - before_warning.count) DESC, file, line LIMIT $limit",
        {"before_tag": before_tag, "after_tag": after_tag, "arch": arch, "limit": limit},
    )
    return {"new": new, "resolved": resolved, "changed": changed}


def get_shift_summary(previous_tag: str, latest_tag: str) -> dict | None:
    """Return a cached virtual-shifter digest for this exact tag pair, if
    generate_shift_summaries.py (or a live chat request) already produced
    one. None if nothing has been generated yet for this pair."""
    rows = _run_query(
        "MATCH (s:ShiftSummary {key:$key}) "
        "RETURN s.previous_tag AS previous_tag, s.latest_tag AS latest_tag, "
        "s.markdown AS markdown, s.generated_at AS generated_at",
        {"key": f"{previous_tag}::{latest_tag}"},
    )
    return rows[0] if rows else None


def store_shift_summary(previous_tag: str, latest_tag: str, markdown: str) -> None:
    """Idempotent MERGE by (previous_tag, latest_tag) -- matches the
    codebase's ImportState hash-and-skip idiom (build_graph.py's
    source_needs_import/mark_source_imported) rather than a separate
    watermark/cursor table. Re-running with the same key overwrites the
    stored markdown (deliberate, e.g. after a generation-logic improvement)
    -- callers that want skip-if-exists behavior call get_shift_summary()
    first. Bypasses _run_query since MERGE/SET are write keywords it blocks
    by design; not added to the read-only TOOLS registry for the same
    reason create_rule/deactivate_rule (graph/alerts.py) aren't."""
    major_minor = re.match(r"^CMSSW_(\d+)_(\d+)_", latest_tag)
    release = f"CMSSW_{major_minor.group(1)}_{major_minor.group(2)}_X" if major_minor else None
    driver = get_driver()
    try:
        with driver.session() as session:
            session.run(
                "MERGE (s:ShiftSummary {key:$key}) "
                "SET s.previous_tag=$previous_tag, s.latest_tag=$latest_tag, "
                "s.release=$release, s.markdown=$markdown, s.generated_at=datetime()",
                key=f"{previous_tag}::{latest_tag}",
                previous_tag=previous_tag, latest_tag=latest_tag,
                release=release, markdown=markdown,
            )
    finally:
        driver.close()


def search_workflow_ids(prefix: str, limit: int = 15) -> list[dict]:
    """Distinct imported workflow IDs starting with `prefix` (e.g. "140."),
    for suggesting a match when an exact workflow ID isn't found or is
    written as a wildcard (e.g. "140.xx"). Complements get_relval_recurrence,
    which needs a real, exact workflow ID. Fetches one extra row over `limit`
    so the caller can tell whether the match set was truncated without a
    separate count query.

    Grouped by workflow_id alone, not (workflow_id, name): the same workflow
    ID can carry different recorded names across IBs (confirmed in real
    data), and a caller listing only the ID would otherwise show the same ID
    twice with no visible difference.
    """
    rows = _run_query(
        "MATCH (relval:RelVal) WHERE relval.workflow_id STARTS WITH $prefix "
        "WITH relval.workflow_id AS workflow_id, collect(relval.name)[0] AS name "
        "RETURN workflow_id, name ORDER BY workflow_id LIMIT $limit",
        {"prefix": prefix, "limit": limit + 1},
    )
    return rows


def _recency_cutoff(days: int | None) -> str | None:
    if days is None:
        return None
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d-%H%M")


def relval_failure_architectures(days: int | None = 7) -> list[str]:
    """Distinct architectures with at least one failed RelVal within the
    given recency window (or every imported IB if days is None). Used to
    decide whether an architecture choice is needed before running
    top_recurring_relval_failures -- IBs of different architectures are
    never silently merged into one answer without the user choosing that,
    same rule as the rest of this codebase's IB-identity handling."""
    rows = _run_query(
        "MATCH (ib:IB)-[:RAN_RELVAL]->(relval:RelVal {status:'FAILED'}) "
        "WHERE ($cutoff IS NULL OR right(ib.tag, 15) >= $cutoff) "
        "AND coalesce(relval.known_error, false) = false "
        "RETURN DISTINCT ib.arch AS arch ORDER BY arch",
        {"cutoff": _recency_cutoff(days)},
    )
    return [row["arch"] for row in rows]


def top_recurring_relval_failures(days: int | None = 7, limit: int = 10, arch: str | None = None) -> list[dict]:
    """Rank workflows by how often they've failed across imported IBs,
    scoped to builds from the last `days` days (by IB tag timestamp), or
    every imported IB if days is None, and to one architecture if given.
    Complements get_relval_recurrence, which answers the single-workflow
    version of the same question -- this one answers "which workflows fail
    a lot" when no workflow is named yet.

    Time filtering reuses the fixed-width `YYYY-MM-DD-HHMM` suffix every IB
    tag ends in, which already sorts correctly as a plain string elsewhere
    in this codebase (e.g. _IB_TAG_SORT_PATTERN) -- no APOC dependency
    needed for a Cypher-side cutoff comparison.
    """
    limit = min(limit, MAX_ROWS)
    return _run_query(
        "MATCH (ib:IB)-[:RAN_RELVAL]->(relval:RelVal) "
        "WHERE ($cutoff IS NULL OR right(ib.tag, 15) >= $cutoff) AND ($arch IS NULL OR ib.arch = $arch) "
        "WITH relval.workflow_id AS workflow_id, relval.name AS name, ib, relval "
        "WITH workflow_id, name, count(relval) AS total_appearances, "
        "sum(CASE WHEN relval.status = 'FAILED' THEN 1 ELSE 0 END) AS failed_appearances, "
        "[tag IN collect(CASE WHEN relval.status = 'FAILED' THEN ib.tag ELSE null END) "
        "WHERE tag IS NOT NULL] AS failed_tag_list "
        "WHERE failed_appearances > 0 "
        "RETURN workflow_id, name, total_appearances, failed_appearances, "
        "failed_tag_list[0..5] AS failed_tags "
        "ORDER BY failed_appearances DESC, total_appearances DESC LIMIT $limit",
        {"cutoff": _recency_cutoff(days), "limit": limit, "arch": arch},
    )


def get_exit_code_names() -> dict[int, str]:
    """Return the full CMSSW exit-code -> category-name table (e.g. 16640 ->
    'OtherCMS'), imported from cms-sw.github.io's exitcodes.json. Small static
    reference data — one query fetches the whole table rather than one lookup
    per row. Bypasses _run_query's MAX_ROWS cap: the table has ~160 entries,
    already over that cap, and silently dropping some would misreport exit
    codes as unknown rather than fail loudly.
    """
    driver = get_driver()
    try:
        with driver.session() as s:
            rows = [dict(r) for r in s.run("MATCH (code:ExitCode) RETURN code.code AS code, code.name AS name")]
    finally:
        driver.close()
    return {row["code"]: row["name"] for row in rows}


def count_warnings_by_package(package: str, ib_tag: str | None = None, arch: str | None = None) -> dict:
    """How many warnings does a package have — both distinct locations and
    total occurrences (these are different numbers, confirmed concretely)."""
    if ib_tag:
        result = _run_query(
            "MATCH (ib:IB {tag:$t})-[:REPORTED]->(w:Warning)-[:IN_PACKAGE]->(pkg:Package {name:$pkg}) "
            "WHERE $arch IS NULL OR ib.arch = $arch "
            "RETURN count(w) AS distinct_locations, sum(w.count) AS total_occurrences",
            {"t": ib_tag, "pkg": package, "arch": arch},
        )
    else:
        result = _run_query(
            "MATCH (w:Warning)-[:IN_PACKAGE]->(pkg:Package {name:$pkg}) "
            "RETURN count(w) AS distinct_locations, sum(w.count) AS total_occurrences",
            {"pkg": package},
        )
    row = result[0] if result else {"distinct_locations": 0, "total_occurrences": 0}
    row["package"] = package
    if not row.get("distinct_locations") and "/" not in package:
        # "HLTrigger" is a subsystem, its warnings are under HLTrigger/*: an exact match said 0 for 212 locations (found 2026-11-05)
        where = "WHERE pkg.name STARTS WITH $prefix " + ("AND ($arch IS NULL OR ib.arch = $arch) " if ib_tag else "")
        head = "MATCH (ib:IB {tag:$t})-[:REPORTED]->(w:Warning)-[:IN_PACKAGE]->(pkg:Package) " if ib_tag else "MATCH (w:Warning)-[:IN_PACKAGE]->(pkg:Package) "
        rows = _run_query(head + where + "RETURN pkg.name AS package, count(w) AS distinct_locations, sum(w.count) AS total_occurrences ORDER BY total_occurrences DESC",
                          {"t": ib_tag, "prefix": f"{package}/", "arch": arch})
        if rows:
            row.update(distinct_locations=sum(r["distinct_locations"] for r in rows), total_occurrences=sum(r["total_occurrences"] for r in rows),
                       scope=f"all {len(rows)} packages under {package}/", subpackages=rows[:10])
    return row


def get_warnings_by_package(package: str, ib_tag: str | None = None, arch: str | None = None, limit: int = 50) -> list[dict]:
    """Get individual warning details for a package. Use count_warnings_by_package
    for counting questions — do NOT count these rows."""
    limit = min(limit, 50)
    if ib_tag:
        return _run_query(
            "MATCH (ib:IB {tag:$t})-[:REPORTED]->(w:Warning)-[:IN_PACKAGE]->(pkg:Package {name:$pkg}) "
            "WHERE $arch IS NULL OR ib.arch = $arch "
            "RETURN w.file AS file, w.line AS line, w.flag AS flag, w.message AS message, "
            "       w.count AS occurrences "
            "ORDER BY w.count DESC LIMIT $lim",
            {"t": ib_tag, "pkg": package, "arch": arch, "lim": limit},
        )
    return _run_query(
        "MATCH (w:Warning)-[:IN_PACKAGE]->(pkg:Package {name:$pkg}) "
        "RETURN w.file AS file, w.line AS line, w.flag AS flag, w.message AS message, "
        "       w.count AS occurrences "
        "ORDER BY w.count DESC LIMIT $lim",
        {"pkg": package, "lim": limit},
    )


def top_packages_by_warnings(ib_tag: str | None = None, arch: str | None = None, limit: int = 20) -> list[dict]:
    """Packages ranked by total warning occurrences."""
    limit = min(limit, MAX_ROWS)
    if ib_tag:
        return _run_query(
            "MATCH (ib:IB {tag:$t})-[:REPORTED]->(w:Warning)-[:IN_PACKAGE]->(pkg:Package) "
            "WHERE $arch IS NULL OR ib.arch = $arch "
            "RETURN pkg.name AS package, count(w) AS distinct_locations, sum(w.count) AS total "
            "ORDER BY total DESC LIMIT $lim",
            {"t": ib_tag, "arch": arch, "lim": limit},
        )
    return _run_query(
        "MATCH (w:Warning)-[:IN_PACKAGE]->(pkg:Package) "
        "RETURN pkg.name AS package, count(w) AS distinct_locations, sum(w.count) AS total "
        "ORDER BY total DESC LIMIT $lim",
        {"lim": limit},
    )


# An internal caller that diffs or counts failing rows must see ALL of them: the digest,
# regression alerts and the Release Explorer passed limit=None, which MAX_ROWS (100) clamped
# per build, so a build type with >100 failures was compared as two arbitrary first-100
# slices. Found live 2026-10-15: CLANG 10-14-2300 had 938 newly failing RelVals and the
# digest listed 100. limit=None means no cap; an int is still clamped to MAX_ROWS (LLM tools).
_UNCAPPED = 1_000_000


def _row_limit(limit: int | None) -> int:
    return _UNCAPPED if limit is None else min(limit, MAX_ROWS)


def get_failing_relvals(ib_tag: str, arch: str | None = None, limit: int | None = 50, include_das_errors: bool = False) -> list[dict]:
    """Failed RelVals for an IB, including sub-IBs when given a primary tag. Excludes
    known_error=true workflows (e.g. "Grid-packs missing asan and non-asan shared
    libraries") to match the real CMSDT dashboard's own failing count/list, which
    excludes them the same way - see ingestion/build_graph.py's _ingest_relval_file for
    where known_error is captured and the live discrepancy that prompted this.

    `limit` caps rows PER MATCHED IB NODE (via a correlated subquery), not globally
    across all of them, and this bypasses _run_query's own MAX_ROWS post-slice -
    otherwise a single heavily-failing sub-IB can consume the entire row budget and
    silently return zero rows for every OTHER variant, including the primary itself,
    even though it has real failures too. Found live (2026-09-09): given a primary
    tag, UBSAN alone had 948/955 RelVals failing; a flat "ORDER BY ib.tag ... LIMIT
    100" (ib.tag sorts UBSAN before the primary tag's own "..._X_..." string) meant
    the primary's own single failing workflow never made it into the result at all.
    generate_shift_summary's diff then saw an empty "before" set for primary and
    reported an already-failing workflow as brand new -- a false "newly failing"
    alert. Per-node limiting guarantees every variant present gets its own fair
    share of the cap instead of one variant starving the rest. limit=None: no cap.

    include_das_errors=True also returns DAS_ERROR results (input files not found), which
    the dashboard counts as failed; each row carries its `status`."""
    limit = _row_limit(limit)
    driver = get_driver()
    try:
        with driver.session() as s:
            rows = [dict(r) for r in s.run(
                "MATCH (ib:IB) "
                "WHERE (ib.tag = $t OR ib.parent_tag = $t) AND ($arch IS NULL OR ib.arch = $arch) "
                "CALL (ib) { "
                "  MATCH (ib)-[:RAN_RELVAL]->(rv:RelVal) "
                "  WHERE (rv.status = 'FAILED' AND coalesce(rv.known_error, false) = false) "
                "     OR ($das AND rv.status = 'DAS_ERROR') "
                "  RETURN rv "
                "  ORDER BY rv.workflow_id "
                "  LIMIT $lim "
                "} "
                "OPTIONAL MATCH (rv)-[:HAS_EXCEPTION]->(exc:RelValException) "
                "WITH ib, rv, collect(DISTINCT exc.step) AS raw_steps "
                "RETURN ib.tag AS ib_tag, ib.variant AS variant, rv.name AS name, "
                "rv.workflow_id AS workflow_id, rv.errors AS errors, rv.exitcode AS exitcode, rv.status AS status, "
                "[s IN raw_steps WHERE s IS NOT NULL] AS steps "
                "ORDER BY ib.tag, rv.workflow_id",
                {"t": ib_tag, "arch": arch, "lim": limit, "das": include_das_errors},
            )]
    finally:
        driver.close()
    # A RelVal can have zero, one, or several linked RelValException rows (a workflow
    # can fail across more than one cmsRun step, or the exception export can simply
    # miss it entirely - see ingest_es_exceptions/_ingest_relval_exception_file). Reduce
    # to one stable, order-independent value per workflow so it's usable as part of a
    # dict/set key (see _diff_failing_relvals's (workflow_id, step, exitcode) match key)
    # - None when no exception data exists for this workflow at all, distinct from any
    # real step name.
    for row in rows:
        steps = sorted(set(row.pop("steps", []) or []))
        row["step"] = ",".join(steps) if steps else None
    return rows


def get_failing_unittests(
    ib_tag: str, arch: str | None = None, limit: int | None = 50, include_sub_ibs: bool = False,
) -> list[dict]:
    """Unit tests with status=FAILED for a given IB. include_sub_ibs=True also pulls
    in every sub-IB whose parent_tag equals ib_tag (same "primary tag expands to its
    sub-IBs" pattern as get_failing_relvals) -- off by default because some callers
    (e.g. server.api_server._failed_unittest_package_listing) already loop over each
    exact sub-IB tag themselves and would double-count sub-IB failures under both
    their own section and the primary's if this defaulted on.

    When include_sub_ibs=True, `limit` caps rows PER MATCHED IB NODE (via a
    correlated subquery) rather than globally, and this bypasses _run_query's own
    MAX_ROWS post-slice -- the identical fix get_failing_relvals needed, for the
    identical reason: a single heavily-failing sub-IB must not crowd out every
    other variant's rows (including the primary's) under one flat limit. limit=None: no cap."""
    capped = limit is not None
    limit = _row_limit(limit)
    if not include_sub_ibs and capped:
        return _run_query(
            "MATCH (ib:IB {tag:$t})-[:RAN_UNITTEST]->(ut:UnitTest {status:'FAILED'}) "
            "WHERE $arch IS NULL OR ib.arch = $arch "
            "RETURN ut.name AS name, ut.errors AS errors, ut.ok AS ok "
            "LIMIT $lim",
            {"t": ib_tag, "arch": arch, "lim": limit},
        )
    driver = get_driver()
    try:
        with driver.session() as s:
            rows = [dict(r) for r in s.run(
                "MATCH (ib:IB) "
                "WHERE (ib.tag = $t OR ($subs AND ib.parent_tag = $t)) AND ($arch IS NULL OR ib.arch = $arch) "
                "CALL (ib) { "
                "  MATCH (ib)-[:RAN_UNITTEST]->(ut:UnitTest {status:'FAILED'}) "
                "  RETURN ut "
                "  ORDER BY ut.name "
                "  LIMIT $lim "
                "} "
                "RETURN ib.tag AS ib_tag, ib.variant AS variant, ut.name AS name, ut.errors AS errors, ut.ok AS ok "
                "ORDER BY ib.tag, ut.name",
                {"t": ib_tag, "arch": arch, "lim": limit, "subs": include_sub_ibs},
            )]
    finally:
        driver.close()
    return rows


_UNIT_PROBLEM_KIND_RANK = {kind: rank for rank, kind in enumerate((
    "fatal_exception", "uncaught_exception", "crash", "sanitizer", "ubsan", "assertion",
    "python_traceback", "infrastructure_error", "message_logger", "generic_error_line"))}
_UNIT_PROBLEM_SEVERITY_RANK = {"fatal": 0, "error": 1, "system": 2, "warning": 3}


def get_unittest_log_details(builds: list[tuple[str, str]]) -> dict[tuple[str, str], dict]:
    """For each (IB tag, arch) -- a sub-IB by its own tag -- what the imported raw
    unit-test logs say: `imported` (any unit TestLogRun), `failed_tests` (full
    "Pkg/Sub/test" names, union over every unit run of that build: CPU and each GPU
    type) and `problems` ({test: (kind, message)}): for each failed test the most
    serious LogProblem with in_failed=true that names it as an owner whose own
    status is not "passed" -- never another test's error. Empty `problems` when the
    log has nothing for a failed test (e.g. CMSSW_20_1_ASAN_X_2026-10-05-2300
    Alignment/OfflineValidation: PrimaryVertex and testPVPlotting failed, no problem)."""
    keys = sorted({f"{tag}:{arch}" for tag, arch in builds if tag and arch})
    out = {(tag, arch): dict(imported=False, failed_tests=[], problems={}) for tag, arch in builds}
    if not keys:
        return out
    driver = get_driver()
    try:
        with driver.session() as session:
            for row in session.run(
                "MATCH (r:TestLogRun {suite:'unit'}) WHERE r.ib_key IN $keys "
                "RETURN r.ib_tag AS tag, r.arch AS arch, r.failed_tests AS failed ORDER BY r.key",
                keys=keys,
            ):
                entry = out.setdefault((row["tag"], row["arch"]), dict(imported=False, failed_tests=[], problems={}))
                entry["imported"] = True
                entry["failed_tests"] = list(dict.fromkeys(entry["failed_tests"] + list(row["failed"] or [])))
            best: dict[tuple, tuple] = {}
            for row in session.run(
                "MATCH (r:TestLogRun {suite:'unit'})-[:HAS_PROBLEM]->(p:LogProblem) "
                "WHERE r.ib_key IN $keys AND p.in_failed AND size(r.failed_tests) > 0 "
                "AND any(o IN p.owners WHERE o IN r.failed_tests) "
                "RETURN r.ib_tag AS tag, r.arch AS arch, r.failed_tests AS failed, p.owners AS owners, "
                "p.owner_statuses AS statuses, coalesce(p.serious, false) AS serious, p.kind AS kind, "
                "p.severity AS severity, coalesce(p.count, 0) AS count, p.message AS message, p.summary AS summary",
                keys=keys,
            ):
                text = row["message"] or row["summary"]
                if not text:
                    continue
                rank = (not row["serious"], _UNIT_PROBLEM_KIND_RANK.get(row["kind"], 99),
                        _UNIT_PROBLEM_SEVERITY_RANK.get(row["severity"], 9), -row["count"])
                statuses = row["statuses"] or []
                for i, owner in enumerate(row["owners"] or []):
                    if owner not in row["failed"] or (i < len(statuses) and statuses[i] == "passed"):
                        continue
                    key = (row["tag"], row["arch"], owner)
                    if key not in best or rank < best[key][0]:
                        best[key] = (rank, row["kind"], text)
    finally:
        driver.close()
    for (tag, arch, owner), (_, kind, text) in best.items():
        out.setdefault((tag, arch), dict(imported=True, failed_tests=[], problems={}))["problems"][owner] = (kind, text)
    return out


def get_unittest_recurrence(packages: list[str], arch: str) -> dict[tuple[str, str], list[tuple[str, str]]]:
    """Every imported result of these unit-test packages on one architecture, keyed
    by (package, variant) -- variant "" for the primary IB -- as [(tag, status)]
    newest first. Same idea as get_relval_recurrence, matched on package + variant +
    arch (a package failing on ASAN says nothing about the primary build)."""
    if not packages:
        return {}
    driver = get_driver()
    try:
        with driver.session() as session:
            rows = [dict(r) for r in session.run(
                "MATCH (u:UnitTest) WHERE u.arch = $arch AND u.name IN $packages "
                "MATCH (ib:IB {ib_key: u.ib_key}) "
                "RETURN u.name AS name, coalesce(ib.variant, '') AS variant, ib.tag AS tag, u.status AS status",
                arch=arch, packages=sorted(set(packages)),
            )]
    finally:
        driver.close()
    out: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for row in sorted(rows, key=lambda r: r["tag"].rsplit("_X_", 1)[-1], reverse=True):
        out.setdefault((row["name"], row["variant"]), []).append((row["tag"], row["status"]))
    return out


def get_relval_workflow_ids(ib_tag: str, arch: str | None = None) -> list[dict]:
    """Every RelVal workflow_id/variant actually ingested for an IB (any status, not
    just FAILED), including sub-IBs when given a primary tag. This is the "did it
    actually run" signal the shift-summary resolved/failing diff needs: a workflow
    absent from get_failing_relvals's FAILED-only list could mean it passed, or it
    could mean this architecture hasn't ingested RelVal results for ib_tag yet (e.g.
    the build is still in progress) -- those two cases must not both read as
    "resolved". Bypasses _run_query's MAX_ROWS cap, like get_exit_code_names: this
    needs the full identity set (an architecture can have ~1000 workflows) to gate a
    correctness check, not a capped sample for a chat answer.
    """
    driver = get_driver()
    try:
        with driver.session() as session:
            rows = [dict(record) for record in session.run(
                "MATCH (ib:IB)-[:RAN_RELVAL]->(rv:RelVal) "
                "WHERE (ib.tag = $t OR ib.parent_tag = $t) "
                "AND ($arch IS NULL OR ib.arch = $arch) "
                "RETURN DISTINCT ib.variant AS variant, rv.workflow_id AS workflow_id",
                t=ib_tag, arch=arch,
            )]
    finally:
        driver.close()
    return rows


def get_unittest_names(ib_tag: str, arch: str | None = None, include_sub_ibs: bool = False) -> list[dict]:
    """Every UnitTest name actually ingested for an IB (any status) - the same "did it
    actually run" signal as get_relval_workflow_ids, for the Unit Tests resolved/failing
    diff. Bypasses _run_query's MAX_ROWS cap for the same reason (needs the full
    identity set to gate a correctness check, not a capped sample).

    include_sub_ibs=True also pulls in every sub-IB whose parent_tag equals ib_tag
    (same pattern as get_failing_unittests/get_relval_workflow_ids) and returns
    `variant` per row -- off by default since the one pre-existing caller expected
    exact-tag-only, primary-only results."""
    driver = get_driver()
    try:
        with driver.session() as session:
            if include_sub_ibs:
                rows = [dict(record) for record in session.run(
                    "MATCH (ib:IB)-[:RAN_UNITTEST]->(ut:UnitTest) "
                    "WHERE (ib.tag = $t OR ib.parent_tag = $t) "
                    "AND ($arch IS NULL OR ib.arch = $arch) "
                    "RETURN DISTINCT ib.variant AS variant, ut.name AS name",
                    t=ib_tag, arch=arch,
                )]
            else:
                rows = [dict(record) for record in session.run(
                    "MATCH (ib:IB {tag:$t})-[:RAN_UNITTEST]->(ut:UnitTest) "
                    "WHERE $arch IS NULL OR ib.arch = $arch "
                    "RETURN DISTINCT ut.name AS name",
                    t=ib_tag, arch=arch,
                )]
    finally:
        driver.close()
    return rows


_PRIMARY_IB_TAG_RE = re.compile(r"^CMSSW_(\d+)_(\d+)_X_(\d{4}-\d{2}-\d{2}-\d{4})$")


def latest_and_previous_primary_tags(arch: str | None = None,
                                     series: tuple[int, int] | None = None) -> tuple[str, str] | None:
    """Return (latest_tag, previous_tag): the two most recent primary builds within
    the newest (highest major.minor) release series, or None if fewer than two
    exist. Lives here (not server/api_server.py) so both the chat "compare two
    latest" resolution and the standalone alerts module (graph/alerts.py -- no
    FastAPI/server dependency by design) can resolve the same "what counts as the
    current default comparison window" without either depending on the other.
    server.api_server._latest_and_previous_ib_tags delegates here."""
    driver = get_driver()
    try:
        with driver.session() as session:
            rows = [dict(record) for record in session.run(
                "MATCH (ib:IB) "
                "WHERE ($arch IS NULL OR ib.arch = $arch) "
                "AND ib.tag =~ '^CMSSW_[0-9]+_[0-9]+_X_[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{4}$' "
                "RETURN DISTINCT ib.tag AS tag",
                arch=arch,
            )]
    finally:
        driver.close()
    if not rows:
        return None

    def version_key(tag: str) -> tuple[int, int, str]:
        major, minor, timestamp = _PRIMARY_IB_TAG_RE.match(tag).groups()
        return (int(major), int(minor), timestamp)

    keyed = [(version_key(row["tag"]), row["tag"]) for row in rows]
    # a named release series ("compare 17_1 latest with previous", found 2026-11-04 comparing
    # 20_1 builds instead); otherwise the newest series
    newest_series = tuple(series) if series else max(key[:2] for key, _ in keyed)
    timestamps = sorted({key[2] for key, _ in keyed if key[:2] == newest_series}, reverse=True)
    if len(timestamps) < 2:
        return None
    major, minor = newest_series
    latest_tag = f"CMSSW_{major}_{minor}_X_{timestamps[0]}"
    previous_tag = f"CMSSW_{major}_{minor}_X_{timestamps[1]}"
    return latest_tag, previous_tag


def variant_previous_tag(current_tag: str, variant: str | None, arch: str) -> str | None:
    """Find the build of this exact sub-IB variant+arch that immediately preceded
    current_tag, scoped to the same release series (matching the recurrence-scoping
    convention used elsewhere, e.g. server.api_server._workflow_evidence_cells) --
    crossing into a different release series would compare against a different
    codebase entirely, not a meaningful regression signal. Used as a fallback
    whenever a variant (primary or sub-IB) has no build at some reference tag (a
    real, common case -- e.g. CPP23 only ever builds on -1100 tags and skips days),
    so a persistently-failing workflow isn't misreported as newly failing just
    because that variant's own build cadence doesn't line up with whatever window
    the caller is anchored to. Returns None (not a graceful-message string) when no
    earlier build of this variant exists at all in the series, so the caller can
    distinguish "no prior build to compare against" from "compared and nothing
    changed". server.api_server._variant_previous_tag delegates here."""
    series_match = re.match(r"^CMSSW_(\d+)_(\d+)_", current_tag)
    if not series_match:
        return None
    series_prefix = f"CMSSW_{series_match.group(1)}_{series_match.group(2)}_"
    driver = get_driver()
    try:
        with driver.session() as session:
            row = session.run(
                "MATCH (ib:IB {arch:$arch}) "
                "WHERE coalesce(ib.variant, '') = coalesce($variant, '') "
                "AND ib.tag STARTS WITH $series_prefix AND ib.tag < $current_tag "
                "RETURN ib.tag AS tag ORDER BY ib.tag DESC LIMIT 1",
                arch=arch, variant=variant, series_prefix=series_prefix, current_tag=current_tag,
            ).single()
    finally:
        driver.close()
    return row["tag"] if row else None


def find_relval_regressions(arch: str | None = None) -> dict:
    """Compare the latest primary build against its previous build, and every
    sub-IB present at the latest build against ITS OWN previous build (same policy
    variant_previous_tag/server.api_server._resolve_comparison_before use for the
    chat comparison, applied uniformly to primary too here -- primary is just
    another variant, variant=None, with the same "does it have a build at the
    reference tag, and if not, fall back" resolution). Returns every newly-failing
    RelVal workflow found either way -- backs the relval_regression alert rule,
    which notifies on any regression since the last build across the whole
    DEFAULT+sub-IB landscape, unlike the other alert rule types which check a
    currently-failing count against one fixed, pre-configured tag.

    Scoped to arch when given; when arch is None, checks every architecture that
    has an imported primary record at the latest tag -- DEFAULT itself is not a
    fixed architecture list (it can be 2 architectures on one build and 5 on the
    next), and each sub-IB can have its own architecture set too."""
    tags = latest_and_previous_primary_tags(arch)
    if not tags:
        return {"latest_tag": None, "previous_tag": None, "newly_failing": []}
    latest_tag, previous_tag = tags

    driver = get_driver()
    try:
        with driver.session() as session:
            architectures = [
                row["arch"] for row in session.run(
                    "MATCH (ib:IB {tag:$tag}) WHERE $arch IS NULL OR ib.arch = $arch "
                    "RETURN DISTINCT ib.arch AS arch",
                    tag=latest_tag, arch=arch,
                )
            ]
    finally:
        driver.close()

    newly_failing = []
    for one_arch in architectures:
        after_rows = get_failing_relvals(latest_tag, arch=one_arch, limit=None)
        before_rows = get_failing_relvals(previous_tag, arch=one_arch, limit=None)
        # "Does this variant's IB node exist at all at previous_tag" must be checked
        # via positive proof (any status, not just FAILED) -- get_relval_workflow_ids,
        # never via "does it have a FAILING row" (get_failing_relvals's before_rows):
        # a variant with a real zero-failure baseline is otherwise indistinguishable
        # from one that doesn't exist at previous_tag at all, since both produce an
        # empty/missing entry -- the identical ambiguity _variant_diff_baseline in
        # server/api_server.py already had to guard against for the chat comparison.
        before_ran_variants = {row["variant"] for row in get_relval_workflow_ids(previous_tag, arch=one_arch)}
        before_ids_by_variant: dict[str | None, set[str]] = {}
        for row in before_rows:
            before_ids_by_variant.setdefault(row["variant"], set()).add(row["workflow_id"])
        after_by_variant: dict[str | None, list[dict]] = {}
        for row in after_rows:
            after_by_variant.setdefault(row["variant"], []).append(row)

        for variant, rows in after_by_variant.items():
            if variant in before_ran_variants:
                before_ids = before_ids_by_variant.get(variant, set())
            else:
                own_current_tag = rows[0]["ib_tag"]
                own_previous_tag = variant_previous_tag(own_current_tag, variant, one_arch)
                if not own_previous_tag:
                    continue  # no baseline at all -- can't claim anything is newly failing
                before_ids = {r["workflow_id"] for r in get_failing_relvals(own_previous_tag, arch=one_arch, limit=None)}
            for row in rows:
                if row["workflow_id"] not in before_ids:
                    newly_failing.append({
                        "variant": variant or "primary", "arch": one_arch,
                        "workflow_id": row["workflow_id"], "name": row["name"],
                    })

    return {"latest_tag": latest_tag, "previous_tag": previous_tag, "newly_failing": newly_failing}


def find_unittest_regressions(arch: str | None = None) -> dict:
    """Same policy as find_relval_regressions, for UnitTest failures instead of
    RelVal workflows: DEFAULT (primary) diffs against its fixed previous build,
    each sub-IB present at the latest build diffs against ITS OWN previous build
    when it has no exact match at previous_tag. "Does this variant exist at
    previous_tag" is checked via get_unittest_names (any status), never via
    get_failing_unittests's before-rows alone, for the identical reason
    find_relval_regressions checks existence via get_relval_workflow_ids -- a
    variant with a real zero-failure baseline is otherwise indistinguishable from
    one that doesn't exist at previous_tag at all. Backs the unittest_regression
    alert rule."""
    tags = latest_and_previous_primary_tags(arch)
    if not tags:
        return {"latest_tag": None, "previous_tag": None, "newly_failing": []}
    latest_tag, previous_tag = tags

    driver = get_driver()
    try:
        with driver.session() as session:
            architectures = [
                row["arch"] for row in session.run(
                    "MATCH (ib:IB {tag:$tag}) WHERE $arch IS NULL OR ib.arch = $arch "
                    "RETURN DISTINCT ib.arch AS arch",
                    tag=latest_tag, arch=arch,
                )
            ]
    finally:
        driver.close()

    newly_failing = []
    for one_arch in architectures:
        after_rows = get_failing_unittests(latest_tag, arch=one_arch, limit=None, include_sub_ibs=True)
        before_rows = get_failing_unittests(previous_tag, arch=one_arch, limit=None, include_sub_ibs=True)
        before_ran_variants = {
            row["variant"] for row in get_unittest_names(previous_tag, arch=one_arch, include_sub_ibs=True)
        }
        before_names_by_variant: dict[str | None, set[str]] = {}
        for row in before_rows:
            before_names_by_variant.setdefault(row["variant"], set()).add(row["name"])
        after_by_variant: dict[str | None, list[dict]] = {}
        for row in after_rows:
            after_by_variant.setdefault(row["variant"], []).append(row)

        for variant, rows in after_by_variant.items():
            if variant in before_ran_variants:
                before_names = before_names_by_variant.get(variant, set())
            else:
                own_current_tag = rows[0]["ib_tag"]
                own_previous_tag = variant_previous_tag(own_current_tag, variant, one_arch)
                if not own_previous_tag:
                    continue  # no baseline at all -- can't claim anything is newly failing
                before_names = {
                    r["name"] for r in
                    get_failing_unittests(own_previous_tag, arch=one_arch, limit=None, include_sub_ibs=True)
                }
            for row in rows:
                if row["name"] not in before_names:
                    newly_failing.append({"variant": variant or "primary", "arch": one_arch, "name": row["name"]})

    return {"latest_tag": latest_tag, "previous_tag": previous_tag, "newly_failing": newly_failing}


def single_ib_status(tag: str, arch: str) -> dict | None:
    """Single-IB build_status/addon_status/qa_status lookup by exact tag+arch -- the
    fallback-path counterpart to a bulk (tag, arch) status query, used when a
    variant has no build at a reference tag and variant_previous_tag resolved a
    substituted tag to look up instead. Shared by server.api_server's chat
    comparison (_variant_status_entry) and find_build_regressions."""
    driver = get_driver()
    try:
        with driver.session() as session:
            row = session.run(
                "MATCH (ib:IB {tag:$tag, arch:$arch}) "
                "OPTIONAL MATCH (ib)-[:HAS_QA_RUN]->(qa:QARun) "
                "OPTIONAL MATCH (qa)-[:HAS_QA_FINDING]->(dup:QAFinding {check:'dupDict'}) "
                "WITH ib, count(DISTINCT qa) AS qa_runs, count(dup) AS dup_findings "
                "RETURN ib.build_status AS build_status, ib.addon_status AS addon_status, "
                "CASE WHEN qa_runs = 0 THEN null WHEN dup_findings > 0 THEN 'error' ELSE 'passed' END AS qa_status",
                tag=tag, arch=arch,
            ).single()
    finally:
        driver.close()
    return dict(row) if row else None


def find_build_regressions(arch: str | None = None) -> dict:
    """Same policy as find_relval_regressions, for the whole-architecture
    build_status/addon_status badges instead of a per-item failure list: DEFAULT
    diffs against its fixed previous build, each sub-IB diffs against ITS OWN
    previous build. A regression here means a badge flipped from anything other
    than 'error' TO 'error' -- the same transition server.api_server's
    _status_diff_rows already detects for the chat comparison and shift digest,
    applied dynamically to "latest vs previous" instead of two explicitly-named
    tags. Backs the build_regression alert rule, which covers BOTH Build and AddOn
    in one check since both are the identical "single flag per architecture+variant"
    shape -- there is no per-item AddOn test data anywhere in this graph to check
    more granularly (see the codebase's explicit "no addon_* rule type" note)."""
    tags = latest_and_previous_primary_tags(arch)
    if not tags:
        return {"latest_tag": None, "previous_tag": None, "newly_failing": []}
    latest_tag, previous_tag = tags

    driver = get_driver()
    try:
        with driver.session() as session:
            rows = [dict(record) for record in session.run(
                "MATCH (ib:IB) WHERE (ib.tag IN $tags OR ib.parent_tag IN $tags) "
                "AND ($arch IS NULL OR ib.arch = $arch) "
                "RETURN ib.tag AS tag, ib.arch AS arch, coalesce(ib.variant, '') AS variant, "
                "ib.parent_tag AS parent_tag, ib.build_status AS build_status, "
                "ib.addon_status AS addon_status",
                tags=[latest_tag, previous_tag], arch=arch,
            )]
    finally:
        driver.close()

    by_arch_variant: dict[str, dict[str, list[dict]]] = {}
    for row in rows:
        by_arch_variant.setdefault(row["arch"], {}).setdefault(row["variant"], []).append(row)

    newly_failing = []
    for one_arch, by_variant in by_arch_variant.items():
        for variant, variant_rows in by_variant.items():
            after_entry = next(
                (r for r in variant_rows if r["tag"] == latest_tag or r["parent_tag"] == latest_tag), None,
            )
            if not after_entry:
                continue
            before_entry = next(
                (r for r in variant_rows if r["tag"] == previous_tag or r["parent_tag"] == previous_tag), None,
            )
            if not before_entry:
                own_previous_tag = variant_previous_tag(after_entry["tag"], variant or None, one_arch)
                before_entry = single_ib_status(own_previous_tag, one_arch) if own_previous_tag else None
            before_build = before_entry.get("build_status") if before_entry else None
            before_addon = before_entry.get("addon_status") if before_entry else None
            variant_name = variant or "primary"
            if after_entry.get("build_status") == "error" and before_build != "error":
                newly_failing.append({"variant": variant_name, "arch": one_arch, "kind": "build"})
            if after_entry.get("addon_status") == "error" and before_addon != "error":
                newly_failing.append({"variant": variant_name, "arch": one_arch, "kind": "addon"})

    return {"latest_tag": latest_tag, "previous_tag": previous_tag, "newly_failing": newly_failing}


def get_build_failures(ib_tag: str, arch: str | None = None, limit: int = 50) -> list[dict]:
    """Architectures with a queue-summary compilation build_status of 'error'
    for an IB, including sub-IBs when given a primary tag. This is the
    queue-summary compWarning/build-status domain, not parsed Clang
    diagnostics -- see the "two warning domains" note in the module docs."""
    limit = min(limit, MAX_ROWS)
    return _run_query(
        "MATCH (ib:IB) "
        "WHERE (ib.tag = $t OR ib.parent_tag = $t) AND ib.build_status = 'error' "
        "AND ($arch IS NULL OR ib.arch = $arch) "
        "RETURN ib.tag AS ib_tag, ib.variant AS variant, ib.arch AS arch, "
        "coalesce(ib.comp_warnings, 0) AS comp_warnings, coalesce(ib.ignored_warnings, 0) AS ignored_warnings "
        "ORDER BY ib.tag, ib.arch LIMIT $lim",
        {"t": ib_tag, "arch": arch, "lim": limit},
    )


def find_prs_before_ib(ib_tag: str, arch: str | None = None, limit: int = 20) -> list[dict]:
    """PRs that merged right before this IB — the first-pass attribution.
    A PR merge is architecture-independent, so ingest_merged_prs attaches
    MERGED_BEFORE to every architecture's IB node sharing this tag -- DISTINCT
    collapses those back to one row per PR instead of one per architecture.
    Newest merged_at first; `p.merged_at IS NULL` sorts first so undated PRs
    (a real minority -- merged_prs_summary.json itself carries no per-PR
    timestamp, so a PR missing one from its own separate import falls back
    to this) are pushed to the end rather than floating to the top, which is
    where openCypher's default null-is-largest ordering would otherwise put
    them under a plain `ORDER BY p.merged_at DESC`."""
    limit = min(limit, MAX_ROWS)
    return _run_query(
        "MATCH (p:PR)-[:MERGED_BEFORE]->(ib:IB {tag:$t}) "
        "WHERE $arch IS NULL OR ib.arch = $arch "
        "OPTIONAL MATCH (p)-[:AUTHORED_BY]->(a:Author) "
        "RETURN DISTINCT p.repo AS repo, p.number AS pr_number, p.title AS title, "
        "       p.merged_at AS merged_at, a.name AS author "
        "ORDER BY p.merged_at IS NULL, p.merged_at DESC LIMIT $lim",
        {"t": ib_tag, "arch": arch, "lim": limit},
    )


def find_prs_merged_between(before_tag: str, after_tag: str, limit: int = 20) -> list[dict]:
    """PRs newly merged as of after_tag's build that were NOT yet merged as of
    before_tag's build -- what changed in the source tree between two specific IB
    builds of the same series/sub-IB (before_tag and after_tag should be an exact
    (tag, tag) pair, e.g. the same sub-IB's tag on two different dates, not two
    different sub-IBs -- comparing across sub-IBs would attribute one variant's
    merges to a totally different variant's regression). Same MERGED_BEFORE edge
    find_prs_before_ib uses, just diffed against a second tag instead of listed for
    one. Like every other PR-attribution helper in this module, a PR merging in this
    window is temporal/relevance evidence only -- it does not prove that PR caused
    any regression observed between the two builds; callers must keep pairing this
    with an explicit non-causal caveat (see the codebase's evidence-only invariant)."""
    limit = min(limit, MAX_ROWS)
    return _run_query(
        "MATCH (p:PR)-[:MERGED_BEFORE]->(after_ib:IB {tag:$after_tag}) "
        "WHERE NOT EXISTS { MATCH (p)-[:MERGED_BEFORE]->(:IB {tag:$before_tag}) } "
        "OPTIONAL MATCH (p)-[:AUTHORED_BY]->(a:Author) "
        "RETURN DISTINCT p.repo AS repo, p.number AS pr_number, p.title AS title, "
        "       p.merged_at AS merged_at, a.name AS author "
        "ORDER BY p.merged_at IS NULL, p.merged_at DESC LIMIT $lim",
        {"before_tag": before_tag, "after_tag": after_tag, "lim": limit},
    )


def search_issues_by_text(term: str, include_comments: bool = False, limit: int = 20) -> dict:
    """Search CMSSW Issue titles/bodies, optionally comments; return total and open counts."""
    limit = min(limit, MAX_ROWS)
    rows = _run_query(
        "MATCH (issue:Issue {repo:'cmssw'}) "
        "WHERE toLower(coalesce(issue.title, '')) CONTAINS toLower($term) "
        "OR toLower(coalesce(issue.body, '')) CONTAINS toLower($term) "
        "OR ($include_comments AND EXISTS { MATCH (issue)-[:HAS_COMMENT]->(comment:GitHubComment) "
        "WHERE toLower(coalesce(comment.body, '')) CONTAINS toLower($term) } "
        ") "
        "WITH issue, "
        "CASE WHEN toLower(coalesce(issue.title, '')) CONTAINS toLower($term) THEN ['title'] ELSE [] END "
        "+ CASE WHEN toLower(coalesce(issue.body, '')) CONTAINS toLower($term) THEN ['body'] ELSE [] END "
        "+ CASE WHEN $include_comments AND EXISTS { MATCH (issue)-[:HAS_COMMENT]->(comment:GitHubComment) "
        "WHERE toLower(coalesce(comment.body, '')) CONTAINS toLower($term) } THEN ['comment'] ELSE [] END "
        "AS matched_fields "
        "ORDER BY issue.updated_at DESC, issue.number DESC "
        "WITH collect({number:issue.number, title:issue.title, state:issue.state, "
        "updated_at:issue.updated_at, matched_fields:matched_fields}) AS issues, "
        "count(issue) AS total_matches, "
        "sum(CASE WHEN toLower(coalesce(issue.state, '')) = 'open' THEN 1 ELSE 0 END) AS open_matches "
        "RETURN total_matches, open_matches, issues[0..$limit] AS issues",
        {"term": term, "include_comments": include_comments, "limit": limit},
    )
    return rows[0] if rows else {"total_matches": 0, "open_matches": 0, "issues": []}


def search_github_mentions(term: str) -> list[dict]:
    """Every PR/Issue (all repos) whose title, description or comments contain the text, and where: one row per
    item with in_title, in_body, human_comments and bot_comments (cmsbuild's automated ones are no report)."""
    needle = term.lower()
    common = ("CASE WHEN item:Issue THEN 'Issue' ELSE 'PR' END AS kind, item.repo AS repo, item.number AS number, item.title AS title, "
              "coalesce(item.state, item.github_state) AS state, item.merged_at AS merged_at, "
              "coalesce(item.created_at, item.github_created_at) AS created_at, head(author) AS author")
    rows = _run_query_all(
        "MATCH (item) WHERE (item:PR OR item:Issue) AND (toLower(coalesce(item.title, '')) CONTAINS $t OR toLower(coalesce(item.body, '')) CONTAINS $t) "
        "OPTIONAL MATCH (item)-[:AUTHORED_BY]->(a:Author) WITH item, collect(a.name) AS author "
        f"RETURN {common}, toLower(coalesce(item.title, '')) CONTAINS $t AS in_title, toLower(coalesce(item.body, '')) CONTAINS $t AS in_body", {"t": needle})
    comments = _run_query_all(
        "MATCH (item)-[:HAS_COMMENT]->(c:GitHubComment) WHERE (item:PR OR item:Issue) AND toLower(c.body) CONTAINS $t "
        "WITH item, sum(CASE WHEN c.author = 'cmsbuild' THEN 0 ELSE 1 END) AS human_comments, sum(CASE WHEN c.author = 'cmsbuild' THEN 1 ELSE 0 END) AS bot_comments "
        "OPTIONAL MATCH (item)-[:AUTHORED_BY]->(a:Author) WITH item, human_comments, bot_comments, collect(a.name) AS author "
        f"RETURN {common}, human_comments, bot_comments", {"t": needle})
    merged = {(r["kind"], r["repo"], r["number"]): {**r, "human_comments": 0, "bot_comments": 0} for r in rows}
    for row in comments:
        entry = merged.setdefault((row["kind"], row["repo"], row["number"]), {**row, "in_title": False, "in_body": False})
        entry["human_comments"], entry["bot_comments"] = row["human_comments"], row["bot_comments"]
    return list(merged.values())


def get_github_item_excerpts(items: list[dict], terms: list[str], chars: int = 700) -> list[dict]:
    """What a PR/Issue says around the given terms: its title, the description's opening and matching part, and people's comments that match. For reading, not searching."""
    needles = [term.lower() for term in terms]

    def around(text: str) -> str:
        lowered = text.lower()
        hit = min((lowered.find(n) for n in needles if n in lowered), default=-1)
        start = max(0, hit - chars // 2) if hit >= 0 else 0
        return " ".join(text[start:start + chars].split())

    excerpts = []
    for item in items:
        label = "Issue" if item["kind"] == "Issue" else "PR"
        row = _run_query_all(
            f"MATCH (x:{label} {{repo:$repo, number:$number}}) OPTIONAL MATCH (x)-[:HAS_COMMENT]->(c:GitHubComment) "
            "WHERE coalesce(c.author, '') <> 'cmsbuild' AND any(n IN $needles WHERE toLower(c.body) CONTAINS n) "
            "WITH x, collect(c.body)[0..2] AS comments RETURN x.title AS title, coalesce(x.body, '') AS body, comments",
            {"repo": item["repo"], "number": item["number"], "needles": needles})
        if row:
            excerpts.append({"id": f"{label} #{item['number']}", "title": row[0]["title"], "description_start": " ".join(row[0]["body"][:250].split()),
                             "description_match": around(row[0]["body"]), "comment_matches": [around(c) for c in row[0]["comments"]]})
    return excerpts


def issue_fix_links(issues: list[int]) -> list[dict]:
    """PRs that GitHub text names as the fix or origin of these issues, with the sentence."""
    return _run_query(
        "MATCH (p:PR {repo:'cmssw'})-[r:FIXES|INTRODUCED]->(i:Issue {repo:'cmssw'}) WHERE i.number IN $issues "
        "WITH i, p, type(r) AS link, collect({source:r.source, evidence:r.evidence}) AS said "
        "RETURN i.number AS issue, link, p.number AS pr, p.title AS title, p.merged_at AS merged_at, p.github_state AS state, "
        "said[0].source AS source, said[0].evidence AS evidence ORDER BY issue DESC, link, pr",
        {"issues": issues})


def find_prs_for_error(error: str, ib_tag: str | None = None, limit: int = 20) -> list[dict]:
    """Find PRs from warnings, test packages, files, titles, descriptions, and comments.
    The evidence field distinguishes source-warning matches from weaker discovery
    signals. None of the results prove that a PR caused an error."""
    limit = min(limit, MAX_ROWS)
    warning_match = (
        "MATCH (ib:IB {tag:$ib_tag})-[:REPORTED]->(w:Warning)"
        "<-[link:MATCHES_WARNING]-(p:PR) "
        if ib_tag
        else "MATCH (p:PR)-[link:MATCHES_WARNING]->(w:Warning) "
    )
    warning_rows = _run_query(
        warning_match
        + "WHERE toLower(w.message) CONTAINS toLower($error) "
        "OR toLower(w.flag) CONTAINS toLower($error) "
        "OR toLower(w.file) CONTAINS toLower($error) "
        "OPTIONAL MATCH (p)-[:AUTHORED_BY]->(a:Author) "
        "RETURN p.repo AS repo, p.number AS pr_number, p.title AS title, "
        "a.name AS author, p.merged_at AS merged_at, p.github_state AS state, count(DISTINCT w) AS matched_warnings, "
        "sum(w.count) AS matched_occurrences, "
        "collect(DISTINCT w.file)[0..5] AS matched_files, "
        "0 AS matched_unit_tests, 0 AS matched_unit_test_errors, [] AS matched_unit_test_packages, "
        "[] AS matched_unit_test_ibs, "
        "'warning_changed_file' AS evidence "
        "ORDER BY matched_occurrences DESC, matched_warnings DESC LIMIT $limit",
        {"error": error, "ib_tag": ib_tag, "limit": limit},
    )
    title_rows = _run_query(
        "MATCH (p:PR) WHERE toLower(p.title) CONTAINS toLower($error) "
        "OPTIONAL MATCH (p)-[:AUTHORED_BY]->(a:Author) "
        "RETURN p.repo AS repo, p.number AS pr_number, p.title AS title, "
        "a.name AS author, p.merged_at AS merged_at, p.github_state AS state, 0 AS matched_warnings, "
        "0 AS matched_occurrences, [] AS matched_files, 0 AS matched_unit_tests, "
        "0 AS matched_unit_test_errors, [] AS matched_unit_test_packages, [] AS matched_unit_test_ibs, "
        "'pr_title' AS evidence "
        "LIMIT $limit",
        {"error": error, "limit": limit},
    )
    description_rows = _run_query(
        "MATCH (p:PR) WHERE toLower(coalesce(p.body, '')) CONTAINS toLower($error) "
        "OPTIONAL MATCH (p)-[:AUTHORED_BY]->(a:Author) "
        "RETURN p.repo AS repo, p.number AS pr_number, p.title AS title, "
        "a.name AS author, p.merged_at AS merged_at, p.github_state AS state, 0 AS matched_warnings, "
        "0 AS matched_occurrences, [] AS matched_files, 0 AS matched_unit_tests, "
        "0 AS matched_unit_test_errors, [] AS matched_unit_test_packages, [] AS matched_unit_test_ibs, "
        "'pr_description' AS evidence LIMIT $limit",
        {"error": error, "limit": limit},
    )
    file_rows = _run_query(
        "MATCH (p:PR)-[:CHANGED_FILE]->(sf:SourceFile) "
        "WHERE toLower(sf.path) CONTAINS toLower($error) "
        "OPTIONAL MATCH (p)-[:AUTHORED_BY]->(a:Author) "
        "RETURN p.repo AS repo, p.number AS pr_number, p.title AS title, "
        "a.name AS author, p.merged_at AS merged_at, p.github_state AS state, 0 AS matched_warnings, "
        "0 AS matched_occurrences, collect(DISTINCT sf.path)[0..5] AS matched_files, "
        "0 AS matched_unit_tests, 0 AS matched_unit_test_errors, "
        "[] AS matched_unit_test_packages, [] AS matched_unit_test_ibs, "
        "'changed_file_path' AS evidence LIMIT $limit",
        {"error": error, "limit": limit},
    )
    test_rows = _run_query(
        "MATCH (ib:IB)-[:RAN_UNITTEST]->(ut:UnitTest {status:'FAILED'})-[:IN_PACKAGE]->(pkg:Package) "
        "MATCH (p:PR)-[:CHANGED_FILE]->(sf:SourceFile) "
        "WHERE ($ib_tag IS NULL OR ib.tag = $ib_tag) "
        "AND (toLower(p.title) CONTAINS toLower($error) "
        "OR toLower(sf.path) CONTAINS toLower($error)) "
        "AND replace(sf.path, 'src/', '') STARTS WITH pkg.name + '/' "
        "WITH DISTINCT p, ut, pkg, ib "
        "OPTIONAL MATCH (p)-[:AUTHORED_BY]->(a:Author) "
        "RETURN p.repo AS repo, p.number AS pr_number, p.title AS title, "
        "a.name AS author, p.merged_at AS merged_at, p.github_state AS state, 0 AS matched_warnings, "
        "0 AS matched_occurrences, [] AS matched_files, count(ut) AS matched_unit_tests, "
        "sum(ut.errors) AS matched_unit_test_errors, "
        "collect(DISTINCT pkg.name)[0..5] AS matched_unit_test_packages, "
        "collect(DISTINCT ib.tag)[0..5] AS matched_unit_test_ibs, "
        "'failed_unit_test_package' AS evidence LIMIT $limit",
        {"error": error, "ib_tag": ib_tag, "limit": limit},
    )
    # cmsbuild is cms-bot: it posts a "Failed Tests" comment on every PR dumping the
    # full exception traceback of *any currently-broken baseline test* as routine CI
    # status, regardless of whether that PR relates to the search term at all (same
    # noise source documented on get_relval_exception_evidence's identical exclusion,
    # found live via PR #51375 matching an unrelated workflow's LogicError purely
    # because cms-bot's boilerplate comment happened to quote it). Excluding bot
    # comments here keeps this a genuine-discussion signal, not CI noise.
    comment_rows = _run_query(
        "MATCH (p:PR)-[:HAS_COMMENT]->(c:GitHubComment) "
        "WHERE c.author <> 'cmsbuild' AND toLower(coalesce(c.body, '')) CONTAINS toLower($error) "
        "WITH DISTINCT p "
        "OPTIONAL MATCH (p)-[:AUTHORED_BY]->(a:Author) "
        "RETURN p.repo AS repo, p.number AS pr_number, p.title AS title, "
        "a.name AS author, p.merged_at AS merged_at, p.github_state AS state, 0 AS matched_warnings, "
        "0 AS matched_occurrences, [] AS matched_files, 0 AS matched_unit_tests, "
        "0 AS matched_unit_test_errors, [] AS matched_unit_test_packages, [] AS matched_unit_test_ibs, "
        "'pr_comment' AS evidence LIMIT $limit",
        {"error": error, "limit": limit},
    )

    merged = {}
    for row in warning_rows + test_rows + file_rows + title_rows + description_rows + comment_rows:
        key = (row["repo"], row["pr_number"])
        existing = merged.get(key)
        if not existing:
            row["evidence"] = [row["evidence"]]
            merged[key] = row
            continue
        existing["evidence"].append(row["evidence"])
        existing["matched_warnings"] = max(existing["matched_warnings"], row["matched_warnings"])
        existing["matched_occurrences"] = max(existing["matched_occurrences"], row["matched_occurrences"])
        existing["matched_files"] = list(dict.fromkeys(existing["matched_files"] + row["matched_files"]))[:5]
        existing["matched_unit_tests"] = max(existing["matched_unit_tests"], row["matched_unit_tests"])
        existing["matched_unit_test_errors"] = max(
            existing["matched_unit_test_errors"], row["matched_unit_test_errors"]
        )
        existing["matched_unit_test_packages"] = list(dict.fromkeys(
            existing["matched_unit_test_packages"] + row["matched_unit_test_packages"]
        ))[:5]
        existing["matched_unit_test_ibs"] = list(dict.fromkeys(
            existing["matched_unit_test_ibs"] + row["matched_unit_test_ibs"]
        ))[:5]

    return sorted(
        merged.values(),
        key=lambda row: (row["matched_occurrences"], row["matched_warnings"], row["merged_at"] or ""),
        reverse=True,
    )[:limit]


def get_relval_exception_evidence(workflow_id: str, ib_tag: str | None = None, limit: int = 5) -> list[dict]:
    """Exception text/module + matching GitHub Issues/PRs for a failed RelVal workflow.

    Searches Issue/PR title+body+non-bot-comments for three terms, ranked by how
    specific a match on each one actually is:
      1. the bare workflow_id (e.g. "140.051") - a *human* writing it in a title/body/
         comment is a strong, deliberate signal (e.g. an Issue titled "Workflow 12846.0
         step 3 crashed..."), unlike cms-bot pasting every tested workflow ID into a
         routine CI comment on every PR, which is why id-only matching (what
         find_prs_for_error was previously called with here) used to be useless - the
         bot noise buried the rare genuine hit. Excluding bot comments (below) fixes that.
      2. the exact exception text (e.g. "LogicError: A muon candidate track has more
         than 5 stations with matching segments...")
      3. the module it failed in (e.g. "EvaluateMuonMVAID") - the weakest/most generic
         of the three, since a module name alone can coincidentally appear in an
         unrelated item.
    Only the single most-specific match per exception signature is returned (workflow_id
    match > exact-text match > module-only match) rather than every coincidental hit, so
    a shifter sees the one item actually worth opening. Also covers Issues, not just
    PRs, since a bug report frequently exists before any fix PR does.

    Queries RelValException by its own workflow_id/ib_tag properties directly, not via
    a (RelVal)-[:HAS_EXCEPTION]->(RelValException) traversal - despite that relationship
    being documented in the schema and used by _relval_exception_answer/_relval_exception_
    list_answer, it is never actually created anywhere in the ingestion pipeline (verified
    live: 0 HAS_EXCEPTION relationships exist in the graph even though RelValException
    nodes are correctly populated). That's a separate, pre-existing ingestion gap - also
    affecting those two chat-interface functions - out of scope for this fix.
    """
    # context (which run/lumi/event it happened on) differs per occurrence even when the
    # exception signature itself is identical, so DISTINCT on all three columns doesn't
    # collapse repeat occurrences of the same failure - fetch a wider raw sample and dedupe
    # on (category, exception) alone below, so a workflow with one dominant failure mode
    # doesn't drown out a second, genuinely different one within a small LIMIT.
    # exception.message (e.g. "A muon candidate track has more than 5 stations...") is
    # used as the search term, not exception.text (which prefixes it with "<category>: ",
    # e.g. "LogicError: A muon..." - that prefix is never how the message is actually
    # quoted verbatim in a GitHub Issue's "Exception Message:" section, so text-with-
    # prefix silently never matches anything; message-alone does).
    cached = _EVIDENCE_CACHE.get((workflow_id, ib_tag, limit))
    if cached and time.monotonic() - cached[0] < _EVIDENCE_CACHE_SECONDS:
        return copy.deepcopy(cached[1])
    driver = get_driver()
    try:
        with driver.session() as session:
            rows = _relval_exception_rows(session, workflow_id, ib_tag)

            def candidates_for(terms: set, limit_: int) -> list[dict]:
                return [dict(record) for record in session.run(
                    _ARTIFACT_EVIDENCE_QUERY + " LIMIT $limit",
                    **_artifact_query_params(terms, {workflow_id}), limit=limit_,
                )]

            return _rank_relval_evidence(workflow_id, rows, candidates_for, limit)
    finally:
        driver.close()


# context (which run/lumi/event it happened on) differs per occurrence even when the
# exception signature itself is identical, so DISTINCT on all three columns doesn't
# collapse repeat occurrences of the same failure - fetch a wider raw sample and dedupe
# on (category, exception) alone below, so a workflow with one dominant failure mode
# doesn't drown out a second, genuinely different one within a small LIMIT.
# exception.message (e.g. "A muon candidate track has more than 5 stations...") is
# used as the search term, not exception.text (which prefixes it with "<category>: ",
# e.g. "LogicError: A muon..." - that prefix is never how the message is actually
# quoted verbatim in a GitHub Issue's "Exception Message:" section, so text-with-
# prefix silently never matches anything; message-alone does).
_RELVAL_EXCEPTION_QUERY = (
    "MATCH (exception:RelValException {workflow_id:$workflow_id}) "
    "WHERE $ib_tag IS NULL OR exception.ib_tag = $ib_tag "
    "RETURN exception.message AS exception, exception.category AS category, exception.context AS context "
    "ORDER BY exception LIMIT 20"
)
# Every cmssw Issue/PR mentioning any of $terms (title, body or a non-bot comment), with
# the terms each one matched, newest first. A full scan of Issues, PRs and ~800k comments
# (~1-2 s), so a digest runs it once for all its workflows (prefetch_relval_exception_evidence).
_ARTIFACT_EVIDENCE_QUERY = (
    "MATCH (item) WHERE item.repo = 'cmssw' AND (item:Issue OR item:PR) "
    # cmsbuild is cms-bot: it posts a "Failed Tests" comment on every PR dumping the
    # full exception traceback of *any currently-broken baseline test* as routine CI
    # status, regardless of whether that PR relates to the failure at all (verified
    # live: PR #51375, "MatrixUtil: ibeos-lfn-sort", matched workflow 140.051's
    # LogicError purely because cms-bot's boilerplate comment happened to quote it).
    # Excluding bot comments here keeps this a genuine-discussion signal.
    "OPTIONAL MATCH (item)-[:HAS_COMMENT]->(comment:GitHubComment) WHERE comment.author <> 'cmsbuild' "
    # each text lowercased once, not once per term: with a digest's ~230 terms (exception
    # messages up to 1000 chars) that is 6 s instead of 81 s, same matches (2026-10-15)
    "WITH item, [toLower(coalesce(item.title, '')), toLower(coalesce(item.body, ''))] "
    "+ collect(toLower(coalesce(comment.body, ''))) AS texts "
    # $patterns[i] is set only for a bare workflow_id term (see _workflow_id_pattern): the
    # cheap CONTAINS goes first, the regex runs only on texts that already contain the id.
    "WITH item, [i IN range(0, size($terms) - 1) WHERE any(text IN texts WHERE text CONTAINS $lterms[i] "
    "AND ($patterns[i] IS NULL OR text =~ $patterns[i])) "
    "| $terms[i]] AS matched_terms "
    "WHERE size(matched_terms) > 0 "
    "RETURN CASE WHEN item:Issue THEN 'Issue' ELSE 'PR' END AS kind, "
    "item.number AS number, item.title AS title, "
    "coalesce(item.state, item.github_state, 'unknown') AS state, "
    "item.merged_at AS merged_at, matched_terms AS matched_terms "
    "ORDER BY number DESC"
)
_EVIDENCE_CACHE: dict[tuple, tuple[float, list]] = {}


def _workflow_id_pattern(workflow_id: str) -> str:
    """Regex (for already-lowercased text) that a bare workflow_id must match to count:
    the id as a whole token, within 60 characters after a word that says it is a
    workflow ("workflow", "wf", "relval", "runTheMatrix", "-l"). A plain substring match
    made short ids hit unrelated text: found live 2026-10-15, "1.0" matched PR #52092's
    "git checkout tags/v3.1.0", "10.0" matched PR #51932's "Max event: 10.0047"."""
    return (
        r"(?s).*(?:\b(?:workflows?|wfs?|relvals?|runthematrix(?:\.py)?)\b|(?<!\w)-l\s)"
        r".{0,60}?(?<![\w.])" + re.escape(workflow_id.lower()) + r"(?!\w|\.\d).*"
    )


def _artifact_query_params(terms, workflow_ids) -> dict:
    terms = sorted(terms)
    return {
        "terms": terms,
        "lterms": [term.lower() for term in terms],
        "patterns": [_workflow_id_pattern(term) if term in workflow_ids else None for term in terms],
    }
_EVIDENCE_CACHE_SECONDS = 300


def _relval_exception_rows(session, workflow_id: str, ib_tag: str | None) -> list[dict]:
    """Up to 3 distinct (category, message) exceptions of a workflow in one build."""
    seen = set()
    deduped = []
    for row in session.run(_RELVAL_EXCEPTION_QUERY, workflow_id=workflow_id, ib_tag=ib_tag):
        row = dict(row)
        key = (row.get("category"), row["exception"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    return deduped[:3]


def _relval_evidence_terms(workflow_id: str, row: dict, include_id: bool = True) -> set:
    module_match = re.search(r"Calling method for module\s+([\w:]+)/", row.get("context") or "")
    module = module_match.group(1) if module_match else None
    return {value for value in ((workflow_id if include_id else None), row["exception"], module) if value}


# A digest with more newly failing workflows than this skips the bare workflow-id search
# terms (exception text and module are kept): each id is one more regex over every
# PR/Issue/comment text, and an id-only match is only ever shown as a weak "names workflow
# X only" note. Found 2026-10-15: 940 newly failing CLANG workflows made one digest ~54 s.
_EVIDENCE_ID_TERMS_MAX_WORKFLOWS = 60


def _rank_relval_evidence(workflow_id: str, rows: list[dict], candidates_for, limit: int,
                          include_id: bool = True) -> list[dict]:
    results = []
    for row in rows:
        exception = row["exception"]
        terms = _relval_evidence_terms(workflow_id, row, include_id)
        if not terms:
            continue
        candidates = candidates_for(terms, limit)
        matches = [match for match in candidates if terms & set(match["matched_terms"])]
        if not matches:
            continue

        # The exact exception message is the most reliable signal - it's a long,
        # distinctive sentence essentially never quoted for an unrelated reason.
        # A bare workflow_id mention ranks below it: even human-authored (not
        # cms-bot noise, already excluded above), a developer can still cite a
        # workflow number as an arbitrary example when testing something
        # unrelated (verified live: PR #51375's author used "140.051" purely as
        # a convenient test case for an --ibeos/LFN-sorting change, unrelated to
        # this exception). Module name alone is the weakest/most generic.
        def specificity(match: dict) -> int:
            matched = set(match["matched_terms"])
            if exception in matched:
                return 3
            if workflow_id in matched:
                return 2
            return 1

        best = max(matches, key=specificity)
        # Only attach the [category] label when the match was actually found via
        # this exact exception's text - otherwise it's decorative, not descriptive:
        # a workflow_id/module-only match can come from a *different* exception
        # occurrence of the same workflow_id (RelValException has no timestamp
        # ordering guarantee), so labeling it with an unrelated category is
        # actively misleading (verified live: workflow 539.0's only stored
        # exception is "XMLDocument: Invalid document structure", but it matched
        # Issue #45872 - a SIGSEGV bug - purely via a developer's comment naming
        # "539.0" as an affected workflow; the XMLDocument label had nothing to do
        # with why that match was found).
        category = row.get("category") if specificity(best) == 3 else None
        # what the match was found by, so a caller can say "mentions workflow 1.0" instead
        # of presenting a workflow_id/module-only hit as if it were about this exception
        matched_by = {3: "exception", 2: "workflow_id", 1: "module"}[specificity(best)]
        results.append({"category": category, "exception": exception, "matches": [best],
                        "matched_by": matched_by,
                        "module": next((t for t in best["matched_terms"] if t not in (exception, workflow_id)), None)})
    return results


def prefetch_relval_exception_evidence(requests: list[tuple[str, str | None]], limit: int = 5) -> None:
    """get_relval_exception_evidence for many (workflow_id, ib_tag) at once, with ONE
    artifact scan for all their search terms instead of one per workflow; results go to
    a short-lived cache that get_relval_exception_evidence reads. Same answers: each
    workflow gets the newest `limit` items matching any of its own terms, with only its
    own terms as matched_terms. Found 2026-10-15: a digest with 62 newly failing RelVals
    took 78-120 s (about 1.1 s per scan), longer than the Shift Console waits."""
    requests = list(dict.fromkeys(requests))
    if not requests:
        return
    include_id = len({workflow_id for workflow_id, _ in requests}) <= _EVIDENCE_ID_TERMS_MAX_WORKFLOWS
    driver = get_driver()
    try:
        with driver.session() as session:
            rows_by_request = {req: _relval_exception_rows(session, req[0], req[1]) for req in requests}
            all_terms = sorted({term for (workflow_id, _), rows in rows_by_request.items()
                                for row in rows for term in _relval_evidence_terms(workflow_id, row, include_id)})
            items = [dict(record) for record in session.run(
                _ARTIFACT_EVIDENCE_QUERY,
                **_artifact_query_params(all_terms, {workflow_id for workflow_id, _ in requests}),
            )] if all_terms else []
    finally:
        driver.close()

    def candidates_for(terms: set, limit_: int) -> list[dict]:
        out = []
        for item in items:  # newest first, like the per-workflow query
            own = [term for term in item["matched_terms"] if term in terms]
            if own:
                out.append(dict(item, matched_terms=own))
                if len(out) == limit_:
                    break
        return out

    now = time.monotonic()
    for (workflow_id, ib_tag), rows in rows_by_request.items():
        _EVIDENCE_CACHE[(workflow_id, ib_tag, limit)] = (
            now, _rank_relval_evidence(workflow_id, rows, candidates_for, limit, include_id))

def shared_header_packages(file_path: str) -> list[dict]:
    """Which packages are all affected by warnings in the same shared header?
    This is the genuinely graph-shaped question — a natural traversal, not a SQL join."""
    return _run_query(
        "MATCH (pkg:Package)-[:CONTAINS]->(sf:SourceFile {path:$fp}) "
        "RETURN pkg.name AS package ORDER BY pkg.name",
        {"fp": file_path},
    )


def warnings_by_checker(ib_tag: str | None = None, limit: int = 20) -> list[dict]:
    """Warnings grouped by checker type (e.g. threadsafety.ConstCast, cms.FunctionChecker)."""
    limit = min(limit, MAX_ROWS)
    if ib_tag:
        return _run_query(
            "MATCH (ib:IB {tag:$t})-[:REPORTED]->(w:Warning)-[:CHECKED_BY]->(chk:Checker) "
            "RETURN chk.name AS checker, count(w) AS distinct_locations, sum(w.count) AS total "
            "ORDER BY total DESC LIMIT $lim",
            {"t": ib_tag, "lim": limit},
        )
    return _run_query(
        "MATCH (w:Warning)-[:CHECKED_BY]->(chk:Checker) "
        "RETURN chk.name AS checker, count(w) AS distinct_locations, sum(w.count) AS total "
        "ORDER BY total DESC LIMIT $lim",
        {"lim": limit},
    )


def search_shifter_docs(query: str, limit: int = 5) -> list[dict]:
    """Search CMSSW/CMSSDT shifter documentation (Jenkins job runbooks,
    release-cycle procedures, CI topology) for background/procedural context
    relevant to a question. This is static documentation, not a live fact
    about any specific IB -- always cite it separately from graph evidence,
    never as a substitute for it."""
    limit = min(limit, MAX_ROWS)
    cypher = (
        "CALL db.index.fulltext.queryNodes('shifterDocText', $query) "
        "YIELD node, score "
        "RETURN node.heading AS heading, node.text AS text, "
        "node.source_path AS source_path, score "
        "ORDER BY score DESC LIMIT $limit"
    )
    driver = get_driver()
    try:
        with driver.session() as s:
            return [dict(r) for r in s.run(cypher, {"query": query, "limit": limit})]
    except Exception:
        # The fulltext index may not exist yet (shifter docs never ingested
        # in this deployment) -- degrade to "no documentation evidence"
        # rather than raising, same as any other tool with no matches.
        return []
    finally:
        driver.close()


_LOG_TERM_STOPWORDS = {
    "exception", "message", "category", "occurred", "while", "processing", "running", "constructing",
    "following", "classes", "however", "reported", "succeeded", "failed", "failure", "begin", "fatal",
    "the", "test", "tests", "error", "errors", "found", "unable", "cmsrun", "cmssw",
}
_LOG_IB_TAG_RE = re.compile(r"\bCMSSW_\d+_\d+_[A-Za-z0-9_]*?X_\d{4}-\d\d-\d\d-\d{4}\b")


def log_search_terms(text: str, limit: int = 12) -> list[str]:
    """The distinctive words of a pasted error: identifiers (CamelCase, with
    digits, '::' or '_'), quoted names and file names -- not English words,
    IB tags, dates or numbers, which say nothing about which problem it is."""
    text = re.sub(r"\b0x[0-9a-fA-F]+\b", " ", _LOG_ARCH_RE.sub(" ", _LOG_IB_TAG_RE.sub(" ", text)))  # addresses
    terms: list[str] = []
    for token in re.findall(r"[A-Za-z_][A-Za-z0-9_.]*[A-Za-z0-9]", text):
        token = token.strip(".")
        if len(token) < 5 or token.lower() in _LOG_TERM_STOPWORDS:
            continue
        identifier_like = (
            re.search(r"[a-z][A-Z]|[A-Z]{2,}[a-z]", token) or re.search(r"\d", token)
            or "_" in token or "." in token
        )
        if identifier_like and token.lower() not in {t.lower() for t in terms}:
            terms.append(token)
    return terms[:limit]


_LOG_ARCH_RE = re.compile(r"\b(?:el|slc|cc|cs|fc|alma|rhel)\d+_[a-z0-9]+_[a-z]+\d+\b")
_LIBRARY_RE = re.compile(r"\blib([A-Za-z0-9_]+)\.so\b")
_PACKAGE_IN_PATH_RE = re.compile(r"/src/([A-Z][A-Za-z0-9]+/[A-Za-z0-9_]+)/")


def _test_log_scanner():
    try:
        import ib_test_log_scanner as scanner  # ingestion/ on the path (scripts, tests)
    except ImportError:
        from ingestion import ib_test_log_scanner as scanner  # repo root on the path (API server)
    return scanner


def parse_pasted_error(text: str) -> dict:
    """Reads a pasted error the way the test-log scanner reads a log, so it can be
    recognised, not just keyword-searched. Uses the scanner's own functions, so the
    paste gets the same keys as the stored problems: signature ids (an exact paste
    is an exact lookup, run-specific text normalized away), the exception category,
    message_names (quoted names in the message -- the most specific part: which
    plugin/class/product), context_names (from the "[N] ..." lines: producer/module
    type and label, cfi plugin name, source type), names (every specific name,
    as stored in LogProblem.names), context_keys ("<category>|<producer>"),
    modules, executable, libraries, packages, IB tags and architectures."""
    scanner = _test_log_scanner()
    # a traceback flattened to one line: read as an empty traceback, whose signature then matched *any* traceback the
    # scanner kept without its error, labelled "this exact error" with unrelated tests (found 2026-11-05)
    text = re.sub(r"(Traceback \(most recent call last\):)[ \t]+(?=\S)", r"\1\n", text)
    lines = text.replace("\r\n", "\n").split("\n")
    if (scanner.EXCEPTION_CATEGORY_RE.search(text) and not any(scanner.FATAL_BEGIN_RE.match(l.strip()) for l in lines)):
        # pasted without the "----- Begin Fatal Exception" banner: the scanner needs it
        lines = ["----- Begin Fatal Exception -----"] + lines + ["----- End Fatal Exception -----"]
    issues = [i for i in scanner.scan_lines(lines) if i["kind"] != "generic_error_line"]
    category = next((i["category"] for i in issues if i["kind"] == "fatal_exception" and i.get("category")), None)
    if not category:  # a fragment like "exception of category 'X' ..." without the rest
        m = re.search(r"exception of category '([^']+)'", text)
        category = m.group(1) if m else None
    message = next((i.get("message") or "" for i in issues if i["kind"] == "fatal_exception"), "")
    read_as_exception = any(i["kind"] == "fatal_exception" for i in issues)
    if not message:
        m = re.search(r"Exception Message:\s*(.+?)(?:-{3,} End Fatal|$)", text, re.S)
        message = " ".join(m.group(1).split()) if m else ""
    if not message and "Traceback (most recent call last)" in text:
        # what a traceback says is its last line; the frames are specific to the paste
        raised = [l.strip() for l in lines if re.match(r"\s*[A-Za-z_][\w.]*(?:Error|Exception|Interrupt|Exit)\b", l)]
        message = raised[-1] if raised else ""
    if not message and not read_as_exception:  # a fragment: all but the context lines is the message
        message = " ".join(l.strip() for l in lines if l.strip() and not scanner.CONTEXT_LINE_RE.match(l))
    details = scanner.problem_details(lines, category)
    context = "\n".join(l for l in lines if scanner.CONTEXT_LINE_RE.match(l))
    context_names = list(dict.fromkeys(
        details["producers"]
        + [label for _, label in scanner.MODULE_RE.findall(context) if len(label) >= 4]
        + scanner.QUOTED_NAME_RE.findall(scanner.PATH_NAME_RE.sub(" ", scanner.MODULE_RE.sub(" ", context)))))
    context_names = [n for n in context_names if n != category and n != details["executable"]]
    message_names = [n for n in dict.fromkeys(scanner.QUOTED_NAME_RE.findall(message))
                     if n != category and n not in context_names]
    return dict(
        signature_ids=list(dict.fromkeys(scanner.signature_id(i["signature"]) for i in issues)),
        kinds=[i["kind"] for i in issues],
        category=category,
        message=message,
        message_names=message_names,
        context_names=context_names,
        names=details["names"],
        context_keys=details["context_keys"],
        modules=details["modules"],
        executable=details["executable"],
        libraries=list(dict.fromkeys(_LIBRARY_RE.findall(text))),
        packages=list(dict.fromkeys(_PACKAGE_IN_PATH_RE.findall(text))),
        ib_tags=list(dict.fromkeys(_LOG_IB_TAG_RE.findall(text))),
        architectures=list(dict.fromkeys(_LOG_ARCH_RE.findall(text))),
    )


def _ib_when(tag: str) -> str:
    return tag[-15:] if _LOG_IB_TAG_RE.fullmatch(tag or "") else ""


MATCH_LEVELS = ("exact", "contains", "related", "module", "same_ib", "weak")
# in the context lines of nearly every CMSSW exception: says nothing about which problem it is
_FRAMEWORK_NAMES = {"eventprocessor", "edproducer", "edanalyzer", "edfilter", "esproducer", "parameterset",
                    "parametersetdescriptions", "inputsource", "eventsetup", "runtocompletion", "streamid"}


_RESULT_CODE_RE = re.compile(r"\b(?:exit\s*code|exit\s*status|return\s*code)\s*[:=]?\s*(-?\d+)\b", re.IGNORECASE)


def result_codes(text: str | None) -> set[str]:
    """The result codes a message states ("failed with exit code 65280"). A signature replaces
    every number with <N>, which is right for run-specific numbers but also joins exit code 65280
    with exit code 256, and those are not the same error (found 2026-11-04)."""
    return set(_RESULT_CODE_RE.findall(text or ""))


def _split_by_result_code(sids: list[str], pasted_codes: set[str]) -> dict[str, dict]:
    """Per signature: which stored problems state another code than the paste. A problem that
    states no code (cut text) stays with the paste: only a different code separates them."""
    rows = _run_query_all(
        "MATCH (p:LogProblem) WHERE p.signature_id IN $sids "
        "RETURN p.signature_id AS sid, p.key AS key, p.ib_tag AS tag, p.text AS text", {"sids": sids})
    split = {sid: {"excluded": [], "other": {}, "same": 0} for sid in sids}
    for row in rows:
        entry = split[row["sid"]]
        codes = result_codes(row["text"])
        if codes and not codes & pasted_codes:
            entry["excluded"].append(row["key"])
            for code in codes:
                entry["other"].setdefault(code, set()).add(row["tag"])
        else:
            entry["same"] += 1
    return split


def _lucene_terms(terms) -> str:
    return " OR ".join('"%s"' % re.sub(r'["\\]', " ", t) for t in terms)


def _channel(driver, cypher: str, params: dict):
    """One search channel in its own session; None when it failed (so a failed
    search is reported as not searched, never as "nothing found")."""
    try:
        with driver.session() as s:
            return [dict(r) for r in s.run(cypher, params)]
    except Exception:
        return None


# the run-specific start of a log line, and anything typed before it ("Is DAS broken? 2026/11/04 17:18:35 ERROR ..."):
# the same line in another build has another time, so it can't be part of a word-for-word search
_LOG_LINE_STAMP_RE = re.compile(r"^.{0,60}?\[?\d{4}[-/]\d{2}[-/]\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:\s*[+-]\d{4})?\]?\s*:?\s*")


def search_test_log_problems_report(text: str, category: str | None = None, limit: int = 5) -> dict:
    """search_test_log_problems plus what was searched: {"problems": [...],
    "searched": [{"by", "key", "found"}...], "failed": [channel names]}.

    The paste is parsed by the scanner itself (parse_pasted_error) and searched
    through five channels at once, merged per problem with how it matched:
      exact     the same signature (category + normalized message) -- a direct lookup
      contains  the stored problem's text contains the pasted text word for word
      related   shares specific names (message names weigh 3; producer/module/library 2;
                other identifiers 1) -- a weight-2+ name or three identifiers; the
                exception category alone never counts
      module    the same producer/executable with the same category, any message
      same_ib   the same category in an IB the paste names (only when nothing exact)
      weak      only one or two ordinary identifiers in common (shown only when
                nothing else matched)
    """
    limit = min(limit, MAX_ROWS)
    try:
        parsed = parse_pasted_error(text)
    except Exception:
        parsed = dict(signature_ids=[], category=None, message="", message_names=[], context_names=[],
                      names=[], context_keys=[], libraries=[], ib_tags=[])
    category = category or parsed["category"]
    weights: dict[str, int] = {}
    for names, weight in ((parsed["message_names"], 3), (parsed["context_names"], 2), (parsed["libraries"], 2),
                          (parsed.get("names") or [], 1), (log_search_terms(parsed["message"] or text), 1)):
        for name in names:
            weights.setdefault(name, weight)
    weights.pop(category or "", None)
    for name in list(weights):
        if name.lower() in _FRAMEWORK_NAMES:
            del weights[name]
    keys = parsed.get("context_keys") or []
    pasted_core = " ".join((parsed["message"] or text).split()).lower()
    pasted_core = _LOG_LINE_STAMP_RE.sub("", pasted_core)
    pasted_tail = re.sub(r"^[a-z][\w:]*[a-z]:\s+", "", pasted_core) if not parsed["category"] else pasted_core
    # the text channel also looks for the paste as a phrase: a line with no identifier-shaped word ("failed to
    # parse X509 proxy ...", "Transport endpoint is not connected") had no search terms at all, so it was
    # reported "searched, 0 found" without being searched (found 2026-11-05)
    text_query = " OR ".join(part for part in (
        _lucene_terms(weights) if weights else "",
        _lucene_terms([pasted_core[:200]]) if len(pasted_core) >= 30 else "",
    ) if part)
    channels = {
        "signature": ("MATCH (g:ProblemSignature) WHERE g.signature_id IN $ids RETURN g.signature_id AS sid",
                      {"ids": parsed["signature_ids"]}) if parsed["signature_ids"] else None,
        "names": ("CALL db.index.fulltext.queryNodes('logProblemNames', $q, {limit: 3000}) YIELD node "
                  "RETURN DISTINCT node.signature_id AS sid, node.names_text AS names_text, "
                  "node.context_keys_text AS keys_text, node.category AS category",
                  {"q": _lucene_terms([t.lower() for t in list(weights) + keys])}) if weights or keys else None,
        "text": ("CALL db.index.fulltext.queryNodes('logProblemText', $q, {limit: 3000}) YIELD node "
                 "RETURN DISTINCT node.signature_id AS sid, node.text AS text, node.summary AS summary, "
                 "node.owners AS owners, node.category AS category",
                 {"q": text_query}) if text_query else None,
        "same IB": ("MATCH (p:LogProblem) WHERE p.ib_tag IN $tags AND p.category = $category "
                    "RETURN p.signature_id AS sid, count(*) AS n ORDER BY n DESC, sid LIMIT 3",
                    {"tags": parsed["ib_tags"], "category": category}) if category and parsed["ib_tags"] else None,
    }
    driver = get_driver()
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {name: pool.submit(_channel, driver, *spec) for name, spec in channels.items() if spec}
            found = {name: future.result() for name, future in futures.items()}
    finally:
        driver.close()
    failed = [name for name, rows in found.items() if rows is None]
    if "names" in failed and "text" not in failed and "text" in found:
        failed.remove("names")  # index not created yet (data imported before it): text covers the names
    rows_of = {name: rows or [] for name, rows in found.items()}

    # per problem: shared names (whole-name match in the names index, or substring in the text)
    shared_by_sid: dict[str, set] = {}
    keys_by_sid: dict[str, set] = {}
    category_of: dict[str, str] = {}
    lowered = {t: t.lower() for t in weights}
    for hit in rows_of.get("names", []):
        tokens = set((hit["names_text"] or "").split())
        key_tokens = set((hit["keys_text"] or "").split())
        shared_by_sid.setdefault(hit["sid"], set()).update(t for t, low in lowered.items() if low in tokens)
        keys_by_sid.setdefault(hit["sid"], set()).update(k for k in keys if k.lower() in key_tokens)
        category_of[hit["sid"]] = hit["category"]
    contains: set[str] = set()
    for hit in rows_of.get("text", []):
        # the summary too: "Assertion failed: __n < this->size()" is the scanner's wording, not the log's
        haystack = ((hit["text"] or "") + " " + (hit.get("summary") or "") + " " + " ".join(hit["owners"] or [])).lower()
        shared_by_sid.setdefault(hit["sid"], set()).update(t for t, low in lowered.items() if low in haystack)
        category_of[hit["sid"]] = hit["category"]
        flat = " ".join(haystack.split())
        # "UnavailableAccelerator: Module x has ...": the log has the message without the category in front (found 2026-11-11, item E4)
        if len(pasted_core) >= 30 and (pasted_core in flat or (len(pasted_tail) >= 30 and pasted_tail in flat)):
            contains.add(hit["sid"])

    match: dict[str, tuple[str, int, list[str]]] = {}  # sid -> (level, score, shared names)
    for row in rows_of.get("signature", []):
        match[row["sid"]] = ("exact", 100, [])
    total_weight = sum(weights.values())
    for sid in set(shared_by_sid) | set(keys_by_sid):
        if sid in match:
            continue
        shared = [t for t in weights if t in shared_by_sid.get(sid, set())]
        score = sum(weights[t] for t in shared) + (1 if category and category_of.get(sid) == category else 0)
        strong = any(weights[t] >= 2 for t in shared) or len(shared) >= 3 or (shared and total_weight < 2)
        if sid in contains:
            match[sid] = ("contains", score, shared)
        elif strong:
            match[sid] = ("related", score, shared)
        elif keys_by_sid.get(sid) and category_of.get(sid) == category:
            match[sid] = ("module", score, sorted(keys_by_sid[sid]))
        elif shared:
            match[sid] = ("weak", score, shared)
    related = [sid for sid, m in match.items() if m[0] == "related"]
    if related:  # far weaker "related" problems are noise next to the best ones
        top = max(match[sid][1] for sid in related)
        for sid in related:
            if match[sid][1] < top * 0.5:
                match[sid] = ("weak",) + match[sid][1:]
    if not any(m[0] == "exact" for m in match.values()):
        for row in rows_of.get("same IB", []):
            if match.get(row["sid"], ("weak",))[0] == "weak":
                match[row["sid"]] = ("same_ib", 0, [])
    if any(m[0] != "weak" for m in match.values()):  # weak matches only when nothing else was found
        match = {sid: m for sid, m in match.items() if m[0] != "weak"}

    searched = []
    if parsed["signature_ids"]:
        searched.append(dict(by="signature", key="the whole error (category + message)",
                             found=len(rows_of.get("signature", []))))
    if len(pasted_core) >= 30:
        searched.append(dict(by="text", key="your pasted text, word for word", found=len(contains)))
    for name in sorted(weights, key=lambda t: -weights[t])[:10]:
        searched.append(dict(by="name", key=name, found=sum(name in v for v in shared_by_sid.values())))
    for key in keys:
        searched.append(dict(by="producer", key=key, found=sum(key in v for v in keys_by_sid.values())))
    if channels["same IB"]:
        searched.append(dict(by="same IB", key=f"{category} in " + ", ".join(parsed["ib_tags"]),
                             found=len(rows_of.get("same IB", []))))
    if not match:
        return {"problems": [], "searched": searched, "failed": failed}
    code_split: dict[str, dict] = {}
    pasted_codes = result_codes(parsed["message"])
    exact_sids = [sid for sid, m in match.items() if m[0] == "exact"]
    if pasted_codes and exact_sids:
        try:
            code_split = _split_by_result_code(exact_sids, pasted_codes)
        except Exception as exc:
            print(f"WARNING: result-code split failed: {exc}")
        for sid, split in code_split.items():
            if split["other"] and not split["same"]:
                match[sid] = ("related", match[sid][1], [])  # same wording, only with other codes: not this error
    rank = {level: i for i, level in enumerate(MATCH_LEVELS)}
    chosen = sorted(match, key=lambda sid: (rank[match[sid][0]], -match[sid][1], sid))[:limit]   # sid: same order every run
    return {"problems": _log_problem_details(chosen, match, code_split), "searched": searched, "failed": failed}


def search_test_log_problems(text: str, category: str | None = None, limit: int = 5) -> list[dict]:
    """Find a pasted error (whole or partial) in the problems scanned from the raw IB
    test logs -- unit tests, addOn tests and RelVal steps, including tests the dashboard
    shows as PASSED. The paste is read by the log scanner itself and searched by its
    signature, its text, every specific name (plugin, class, producer/module type and
    label, library) and its producer; each result says how it matched ("match":
    exact / contains / related / module / same_ib / weak; "shared_terms"). Returns one
    entry per distinct problem across all imported IBs: which tests/workflows hit it
    and with what status, which IBs/architectures, first and last IB seen, whether
    newer builds of the same series no longer show it, the modules it was raised in,
    and one evidence excerpt with its log location. Text matches only -- not a cause."""
    return search_test_log_problems_report(text, category, limit)["problems"]


def _log_problem_details(chosen: list[str], match: dict, code_split: dict | None = None) -> list[dict]:
    code_split = code_split or {}
    # problems stating another code than the paste are left out of the counts when some state the
    # same code; when none does, they are all that is known about this wording and stay
    excluded = [key for split in code_split.values() if split["same"] for key in split["excluded"]]
    rows = _run_query(
        "MATCH (p:LogProblem) WHERE p.signature_id IN $sids AND NOT p.key IN $excluded "
        "WITH p ORDER BY p.ib_tag DESC, p.arch, p.key "
        "WITH p.signature_id AS sid, collect(p) AS ps "
        "RETURN sid, ps[0].kind AS kind, ps[0].category AS category, ps[0].summary AS summary, "
        "ps[0].origin AS origin, ps[0].evidence AS evidence, ps[0].ib_tag AS example_tag, "
        "ps[0].arch AS example_arch, ps[0].server_path AS example_path, ps[0].example_member AS example_member, "
        "ps[0].example_line AS example_line, "
        "[x IN ps | {tag:x.ib_tag, arch:x.arch, variant:coalesce(x.run_variant, ''), suite:x.suite}] AS places, "
        "head([x IN ps WHERE x.intentional_hint IS NOT NULL | x.intentional_hint]) AS intentional_hint",
        {"sids": chosen, "excluded": excluded},
    )
    # owners and modules are counted by the database: a common message ("%MSG-e ...") has
    # ~1k problems with 600k owners, and concatenating those lists in Cypher took 40 s per paste
    owner_rows = _run_query_all(  # one row per test: never cut at MAX_ROWS
        "MATCH (p:LogProblem) WHERE p.signature_id IN $sids AND NOT p.key IN $excluded "
        "UNWIND range(0, size(p.owners) - 1) AS i "
        "RETURN p.signature_id AS sid, p.suite AS suite, p.owners[i] AS owner, p.owner_statuses[i] AS status, "
        "count(*) AS n ORDER BY sid, suite, owner",
        {"sids": chosen, "excluded": excluded},
    )
    module_rows = _run_query_all(
        "MATCH (p:LogProblem) WHERE p.signature_id IN $sids AND NOT p.key IN $excluded "
        "WITH p ORDER BY p.ib_tag DESC UNWIND coalesce(p.modules, []) AS m "
        "WITH p.signature_id AS sid, m, count(*) AS n ORDER BY n DESC, m "
        "RETURN sid, collect(m)[0..10] AS modules",
        {"sids": chosen, "excluded": excluded},
    )
    owners_of: dict[str, list] = {}
    for r in owner_rows:
        owners_of.setdefault(r["sid"], []).append(r)
    modules_of = {r["sid"]: r["modules"] for r in module_rows}
    for row in rows:
        row["owner_counts"] = owners_of.get(row["sid"], [])
        row["all_modules"] = modules_of.get(row["sid"], [])
    results = []
    order = {sid: i for i, sid in enumerate(chosen)}
    for row in sorted(rows, key=lambda r: order.get(r["sid"], len(order))):
        places = row.pop("places")
        tests: dict[str, dict] = {}
        for entry in row.pop("owner_counts"):
            status = entry["status"]
            counts = tests.setdefault(entry["owner"], {"suite": entry["suite"], "passed": 0, "failed": 0, "other": 0})
            counts[status if status in ("passed", "failed") else "other"] += entry["n"]
        tags = sorted({p["tag"] for p in places}, key=lambda tag: (_ib_when(tag), tag))
        series_last: dict[tuple, str] = {}
        for p in places:
            key = (p["tag"][:-15], p["arch"], p["variant"], p["suite"])
            series_last[key] = max(series_last.get(key, ""), _ib_when(p["tag"]))
        newer = _run_query(
            "UNWIND $series AS s MATCH (r:TestLogRun {arch:s.arch, run_variant:s.variant, suite:s.suite}) "
            "WHERE r.ib_tag STARTS WITH s.prefix AND substring(r.ib_tag, size(r.ib_tag) - 15) > s.last "
            "RETURN s.prefix + s.arch + s.variant + s.suite AS key, count(r) AS newer_builds, max(r.ib_tag) AS newest",
            {"series": [dict(prefix=k[0], arch=k[1], variant=k[2], suite=k[3], last=v)
                        for k, v in series_last.items()]},
        ) if series_last else []
        row.update(
            match=match[row['sid']][0], shared_terms=match[row['sid']][2],
            modules=list(dict.fromkeys(row.pop('all_modules') or []))[:10],
            tests=tests, ib_tags=tags, ib_count=len(tags), first_seen_tag=tags[0] if tags else None,
            last_seen_tag=tags[-1] if tags else None,
            architectures=sorted({p["arch"] for p in places}),
            variants=sorted({p["variant"] for p in places if p["variant"]}),
            places=[f"{p['tag']} {p['arch']}{' ' + p['variant'] if p['variant'] else ''} ({p['suite']})"
                    for p in places],
            series_total=len(series_last),
            series_gone=[dict(r) for r in newer if r["newer_builds"]],
            other_result_codes=sorted(
                ({"code": code, "ib_count": len(ib_tags), "example": max(ib_tags, key=lambda tag: (_ib_when(tag), tag))}
                 for code, ib_tags in code_split.get(row["sid"], {}).get("other", {}).items()),
                key=lambda item: (-item["ib_count"], item["code"])),
        )
        results.append(row)
    return results


def test_log_coverage() -> dict:
    """First/last IB whose raw test logs are imported, and how many zips."""
    rows = _run_query(
        "MATCH (r:TestLogRun) WITH substring(r.ib_tag, size(r.ib_tag) - 15) AS w, r "
        "RETURN min(w) AS first, max(w) AS last, count(r) AS runs"
    )
    return rows[0] if rows else {"first": None, "last": None, "runs": 0}


_IB_PARTS_RE = re.compile(r"^(CMSSW_\d+_\d+)(?:_(.+))?_X_(\d{4}-\d{2}-\d{2}-\d{4})$")
TEST_LOG_CHANGES_CAVEAT = (
    "Problems found in the raw logs of tests and RelVal steps the dashboard reports as PASSED. "
    "A problem listed here is evidence to look at, not a test failure: some tests raise errors on "
    "purpose (see intentional_hint), and nothing is marked expected automatically.")


def _test_log_owner_ran(owner: str, suite: str, ran: set[str]) -> bool:
    """Whether a problem's owner (test, addOn test:stepN, or workflow:stepN) ran in a run."""
    if owner.startswith("/(outside any test)"):
        return True
    if suite == "relval":
        owner = owner.split(":step", 1)[0]
    return owner in ran


def _incomplete_run_note(run: dict) -> str:
    """A RelVal run cms-bot zipped after its 10-hour wait, with jobs missing."""
    done, total = run.get("jobs_done"), run.get("jobs_total")
    counts = f"only {done} of {total}" if done is not None and total else "not all"
    why = "so far, still running" if run.get("closed") is False else "cms-bot stopped waiting after 10 hours"
    return (f"{counts} RelVal jobs reported back ({why}): "
            "workflows of the missing jobs are unknown, not clean")


def get_test_log_changes(to_tag: str, from_tag: str, arch: str | None = None) -> dict:
    """Serious problems inside PASSED tests/RelVal steps (raw IB test logs) that are
    new, gone or still present between two builds of a release series: the primary
    IB and every sub-IB of the same timestamp (ASAN, DBG, ...), per architecture,
    suite (unit/addon/relval) and GPU/other run variant. Each such track is compared
    with the same track at from_tag, or -- when that build has no imported log of it
    -- with the track's own previous imported build (baseline_note says so), the
    same policy as the shift digest. A track without any earlier build is not
    compared at all (listed in no_baseline): every problem would look new.
    Only serious kinds (exceptions, sanitizers, crashes, assertions, tracebacks,
    infrastructure errors); MessageLogger warnings and generic error lines are not
    reported. A problem is identified by (test, signature) inside one track."""
    to_parts, from_parts = _IB_PARTS_RE.match(to_tag or ""), _IB_PARTS_RE.match(from_tag or "")
    if not to_parts or not from_parts:
        raise ValueError("from and to must be IB tags like CMSSW_20_1_X_2026-10-12-1100")
    release, _, to_when = to_parts.groups()
    from_release, _, from_when = from_parts.groups()
    driver = get_driver()
    try:
        with driver.session() as session:
            run_rows = [dict(r) for r in session.run(
                "MATCH (r:TestLogRun) WHERE r.ib_tag STARTS WITH $prefix AND r.ib_tag ENDS WITH $when "
                "AND ($arch IS NULL OR r.arch = $arch) "
                "RETURN r.key AS key, r.ib_tag AS tag, r.arch AS arch, r.suite AS suite, "
                "coalesce(r.run_variant, '') AS run_variant, "
                "r.passed_tests + r.failed_tests + r.other_tests AS ran, "
                "r.jobs_done AS jobs_done, r.jobs_total AS jobs_total, r.complete AS complete, "
                "r.closed AS closed, coalesce(r.not_scanned, []) AS not_scanned",
                prefix=release + "_", when=to_when, arch=arch)]
            to_runs = {}
            for row in run_rows:
                parts = _IB_PARTS_RE.match(row["tag"])
                if parts and parts.group(1) == release and parts.group(3) == to_when:
                    to_runs[row["key"]] = dict(row, flavor=parts.group(2) or "")
            tracks = [dict(id=key, arch=r["arch"], suite=r["suite"], variant=r["run_variant"],
                           prefix=f"{from_release}_{r['flavor'] + '_' if r['flavor'] else ''}X_")
                      for key, r in to_runs.items()]
            base_rows = [dict(r) for r in session.run(
                "UNWIND $tracks AS t MATCH (r:TestLogRun {arch:t.arch, suite:t.suite, run_variant:t.variant}) "
                "WHERE r.ib_tag STARTS WITH t.prefix AND size(r.ib_tag) = size(t.prefix) + 15 "
                "AND substring(r.ib_tag, size(r.ib_tag) - 15) < $to_when "
                "RETURN t.id AS track, r.key AS key, r.ib_tag AS tag, "
                "r.passed_tests + r.failed_tests + r.other_tests AS ran, "
                "coalesce(r.not_scanned, []) AS not_scanned",
                tracks=tracks, to_when=to_when)] if tracks else []
            # the same track at from_tag if imported, else its own newest earlier build
            baselines: dict[str, dict] = {}
            for row in sorted(base_rows, key=lambda r: (r["tag"].endswith(from_when), r["tag"])):
                baselines[row["track"]] = row
            keys = list(to_runs) + [b["key"] for b in baselines.values()]
            problem_rows = [dict(r) for r in session.run(
                "MATCH (r:TestLogRun)-[:HAS_PROBLEM]->(p:LogProblem) WHERE r.key IN $keys AND p.serious "
                "RETURN r.key AS run, p.signature_id AS sid, p.kind AS kind, p.category AS category, "
                "p.summary AS summary, p.message AS message, p.origin AS origin, "
                "p.intentional_hint AS intentional_hint, p.owners AS owners, p.owner_statuses AS statuses, "
                "left(p.evidence, 3000) AS evidence, p.server_path AS server_path, "
                "p.example_member AS member, p.example_line AS line",
                keys=keys)] if keys else []
    finally:
        driver.close()

    by_run: dict[str, list[dict]] = {}
    for row in problem_rows:
        by_run.setdefault(row["run"], []).append(row)

    def passed_pairs(run_key: str) -> dict[tuple, dict]:
        pairs = {}
        for row in by_run.get(run_key, []):
            for owner, status in zip(row["owners"] or [], row["statuses"] or []):
                if status == "passed":
                    pairs[(owner, row["sid"])] = row
        return pairs

    archs: dict[str, dict] = {}
    new_pairs: list[tuple] = []
    for key, run in sorted(to_runs.items(), key=lambda kv: (kv[1]["arch"], kv[1]["flavor"], kv[1]["suite"],
                                                            kv[1]["run_variant"])):
        entry = archs.setdefault(run["arch"], dict(arch=run["arch"], tracks=[], new={}, gone={},
                                                   still_present=0, no_baseline=[]))
        base = baselines.get(key)
        track = dict(variant=run["flavor"] or "primary", run_variant=run["run_variant"], suite=run["suite"],
                     tag=run["tag"], baseline_tag=base["tag"] if base else None, baseline_note=None)
        if run.get("complete") is False:
            track["incomplete_note"] = _incomplete_run_note(run)
        entry["tracks"].append(track)
        place = dict(variant=track["variant"], run_variant=run["run_variant"], suite=run["suite"], tag=run["tag"])
        if base is None:
            track["baseline_note"] = "no earlier imported build of this track: not compared"
            entry["no_baseline"].append(place)
            continue
        if not base["tag"].endswith(from_when):
            track["baseline_note"] = (f"no imported log at {from_when}: compared with its own previous "
                                      f"build {base['tag']}")
        now, before = passed_pairs(key), passed_pairs(base["key"])
        ran_now, unread_now = set(run["ran"] or []), set(run.get("not_scanned") or [])
        unread_before = set(base.get("not_scanned") or [])
        for pair, row in now.items():
            if pair in before:
                entry["still_present"] += 1
                continue
            group = entry["new"].setdefault(row["sid"], dict(
                signature_id=row["sid"], kind=row["kind"], category=row["category"], summary=row["summary"],
                message=row["message"], origin=row["origin"], intentional_hint=row["intentional_hint"],
                evidence=row["evidence"], log=dict(server_path=row["server_path"], member=row["member"],
                                                   line=row["line"]), tests=[]))
            test = dict(place, name=pair[0], baseline_tag=base["tag"],
                        ran_in_baseline=pair[0] not in unread_before and _test_log_owner_ran(
                            pair[0], run["suite"], set(base["ran"] or [])))
            group["tests"].append(test)
            # same key as ingest_test_logs.first_seen_key: per release series
            new_pairs.append((f"{run['suite']}|{release}|{pair[0]}|{row['sid']}", test))
        for pair, row in before.items():
            if pair in now or pair[0] in unread_now or not _test_log_owner_ran(pair[0], run["suite"], ran_now):
                continue  # still there, or the test didn't run (or wasn't read) this time: nothing to say
            group = entry["gone"].setdefault(row["sid"], dict(
                signature_id=row["sid"], kind=row["kind"], category=row["category"], summary=row["summary"],
                tests=[]))
            group["tests"].append(dict(place, name=pair[0], baseline_tag=base["tag"]))

    if new_pairs:  # when each (test, problem) was first seen, and when the problem itself was
        firsts = {r["key"]: r["tag"] for r in _run_query_all(
            "MATCH (f:ProblemFirstSeen) WHERE f.key IN $keys RETURN f.key AS key, f.first_seen_tag AS tag",
            {"keys": sorted({k for k, _ in new_pairs})})}
        for k, test in new_pairs:
            first = firsts.get(k)
            test["first_seen_tag"] = first
            # seen for this test before the baseline, absent in it: it came back
            test["returned"] = bool(first and _ib_when(first) < _ib_when(test["baseline_tag"]))
    sids = sorted({sid for e in archs.values() for sid in e["new"]})
    sig_first = {r["sid"]: r for r in _run_query_all(
        "MATCH (s:ProblemSignature) WHERE s.signature_id IN $sids "
        "RETURN s.signature_id AS sid, s.first_seen_tag AS first, s.last_seen_tag AS last",
        {"sids": sids})} if sids else {}

    def ordered(groups) -> list[dict]:
        return sorted(groups, key=lambda g: (-len(g["tests"]), g["kind"], g["summary"] or ""))

    out_archs = []
    totals = dict(new_problems=0, new_tests=0, returned_problems=0, returned_tests=0,
                  gone_problems=0, gone_tests=0, still_present=0)
    for name in sorted(archs):
        entry = archs[name]
        # "new" = first time ever for that test; "returned" = seen for that test before the
        # baseline but not in it (intermittent): a shifter must be able to tell them apart
        new, returned = [], []
        for group in entry["new"].values():
            group["first_seen_tag"] = (sig_first.get(group["signature_id"]) or {}).get("first")
            for target, flag in ((new, False), (returned, True)):
                tests = [t for t in group["tests"] if bool(t.get("returned")) == flag]
                if tests:
                    target.append(dict(group, tests=tests))
        new, returned, gone = ordered(new), ordered(returned), ordered(entry["gone"].values())
        for label, groups in (("new", new), ("returned", returned), ("gone", gone)):
            totals[f"{label}_problems"] += len(groups)
            totals[f"{label}_tests"] += sum(len(g["tests"]) for g in groups)
        totals["still_present"] += entry["still_present"]
        out_archs.append(dict(entry, new=new, returned=returned, gone=gone))
    coverage = test_log_coverage()
    return dict(
        to=to_tag, **{"from": from_tag}, arch=arch,
        coverage=dict(to_imported=bool(to_runs), runs=len(to_runs), newest_imported=coverage.get("last"),
                      incomplete=[dict(tag=r["tag"], arch=r["arch"], suite=r["suite"], run_variant=r["run_variant"],
                                       jobs_done=r["jobs_done"], jobs_total=r["jobs_total"], note=_incomplete_run_note(r))
                                  for _, r in sorted(to_runs.items()) if r.get("complete") is False],
                      message=None if to_runs else (
                          f"No test logs imported yet for {to_tag}"
                          + (f" on {arch}" if arch else "")
                          + f" (newest imported build: {coverage.get('last') or 'none'})."
                            " This is not the same as zero problems.")),
        totals=totals, architectures=out_archs, caveat=TEST_LOG_CHANGES_CAVEAT,
    )


def _run_query_all(cypher: str, params: dict | None = None) -> list[dict]:
    """_run_query without the MAX_ROWS cap, for internal lookups by key lists."""
    _enforce_read_only(cypher)
    driver = get_driver()
    try:
        with driver.session() as s:
            return [dict(r) for r in s.run(cypher, params or {})]
    finally:
        driver.close()


# other people's conversations, feedback and router logs are never answer evidence: found
# 2026-10-16, a pasted "MATCH (n) RETURN n LIMIT 5" showed another session's ChatSession node
_PRIVATE_LABELS = frozenset({"ChatSession", "ChatTurn", "ChatPlanDecision", "ChatPendingPlan", "UserFeedback",
                             "RouterShadowLog"})
_PRIVATE_LABEL_RE = re.compile(r":\s*`?(?:" + "|".join(sorted(_PRIVATE_LABELS)) + r")\b")


def _holds_private_node(value) -> bool:
    labels = getattr(value, "labels", None)
    if labels is not None and set(labels) & _PRIVATE_LABELS:
        return True
    if isinstance(value, (list, tuple)):
        return any(_holds_private_node(v) for v in value)
    if isinstance(value, dict):
        return any(_holds_private_node(v) for v in value.values())
    return False


def query_graph(cypher: str) -> dict:
    """Run a read-only Cypher query. Call get_graph_schema() first to see
    available node labels, properties, and edge types."""
    if _PRIVATE_LABEL_RE.search(cypher):
        return {"ok": False, "error": "Chat sessions, feedback and router logs are not queryable."}
    try:
        rows = [row for row in _run_query(cypher) if not _holds_private_node(row)]
        return {"ok": True, "rows": rows, "count": len(rows)}
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# Tool registry for the agent
TOOLS = {
    "get_graph_schema": get_graph_schema,
    "get_database_overview": get_database_overview,
    "list_ib_tags": list_ib_tags,
    "count_warnings_by_package": count_warnings_by_package,
    "get_warnings_by_package": get_warnings_by_package,
    "top_packages_by_warnings": top_packages_by_warnings,
    "get_failing_relvals": get_failing_relvals,
    "get_failing_unittests": get_failing_unittests,
    "get_build_failures": get_build_failures,
    "find_prs_before_ib": find_prs_before_ib,
    "find_prs_merged_between": find_prs_merged_between,
    "search_issues_by_text": search_issues_by_text,
    "find_prs_for_error": find_prs_for_error,
    "shared_header_packages": shared_header_packages,
    "warnings_by_checker": warnings_by_checker,
    "search_shifter_docs": search_shifter_docs,
    "search_test_log_problems": search_test_log_problems,
    "query_graph": query_graph,
}


def _with_int_limit(fn):
    """The LLM sometimes passes limit as a string ("50"): `min("50", MAX_ROWS)` then raised "'<' not supported
    between instances of 'int' and 'str'", shown to a user as the answer (found 2026-11-04)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        if isinstance(kwargs.get("limit"), str):
            try:
                kwargs["limit"] = int(kwargs["limit"])
            except ValueError:
                kwargs.pop("limit")
        return fn(*args, **kwargs)
    return wrapper


from graph.analytics import ANALYTICS_TOOLS, find_prs_merged_between as _prs_between_with_merge_times  # noqa: E402

TOOLS = {**ANALYTICS_TOOLS, **{name: _with_int_limit(fn) for name, fn in TOOLS.items()}}
TOOLS["find_prs_merged_between"] = _with_int_limit(_prs_between_with_merge_times)  # the rules keep this module's own, which the shift digest depends on
