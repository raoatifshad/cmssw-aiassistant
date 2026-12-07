"""Reads the data that "all IBs" questions walk, so it is in Neo4j's page cache.

After a restart the cache is empty. On a network disk the first wide question then
reads its pages one by one from disk: minutes instead of about a second.
Neo4j Community has no warm-up of its own (Enterprise only). Read-only.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "graph"))
from neo4j_conn import get_driver  # noqa: E402

# properties() reads every value, not only the record
QUERIES = {
    "RelVals": "MATCH (:IB)-[:RAN_RELVAL]->(r:RelVal) RETURN count(properties(r))",
    "unit tests": "MATCH (:IB)-[:RAN_UNITTEST]->(u:UnitTest) RETURN count(properties(u))",
    "test-log problems": "MATCH (:IB)-[:HAS_TEST_LOG]->(:TestLogRun)-[:HAS_PROBLEM]->(p:LogProblem) RETURN count(properties(p))",
}


def main() -> int:
    driver = get_driver()
    try:
        with driver.session() as session:
            for name, query in QUERIES.items():
                started = time.time()
                count = session.run(query).single()[0]
                print(f"{name}: {count} read in {time.time() - started:.0f} s", flush=True)
    finally:
        driver.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
