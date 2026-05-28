"""eval/load_test.py — Multi-user load test via HTTP against the UI server.

Creates N independent user sessions (each with its own PlanningOrchestrator on
the server side) and fires concurrent chat requests through them. This tests
the full production stack: Container Apps autoscaling, per-user orchestrator
isolation, MCP backend containers, sticky sessions, and Azure OpenAI rate limits.

Prerequisites:
    - The UI server must be running (locally or on Azure)
    - You need a valid graph_token and sf_token (obtained via OAuth once)

Usage (from project root):
    # Against local server (authenticate first, tokens cached in .load_test_tokens.json)
    python eval/load_test.py --concurrency 3 5 10 50

    # Against Azure deployment
    python eval/load_test.py --url https://graphxmaf-ui.whitemushroom-38caf70a.swedencentral.azurecontainerapps.io --concurrency 3 5 10

    # With MLflow logging
    python eval/load_test.py --concurrency 3 5 10 50 --mlflow --version multiuser-v1

    # Provide tokens explicitly (skip interactive auth)
    python eval/load_test.py --graph-token <token> --sf-token <token>

Flags:
    --url           Base URL of the UI server [default: http://localhost:8090]
    --concurrency   Space-separated list of concurrency levels [default: 3 5 10 50]
    --repeats       Repetitions per level, results are averaged [default: 2]
    --graph-token   Microsoft Graph access token (or set GRAPH_TOKEN env var)
    --sf-token      Salesforce session token (or set SF_TOKEN env var)
    --mlflow        Log results to MLflow
    --version       Label for the MLflow run [default: load-test]
    --timeout       Per-request timeout in seconds [default: 300]

Example output:
    Concurrency   avg (s)   p50 (s)   p95 (s)  max (s)  errors  note
    -----------  --------  --------  --------  --------  ------  ----
              3      24.9      24.8      24.8      42.4       0  ✓ parallel
              5      22.5      17.2      25.3      37.1       0  ✓ parallel
             10      29.5      29.1      49.9      51.8       0  ✓ parallel
             50      33.6      27.9      57.1     162.5       0

Interpreting results:
    - Each concurrent "user" has its own session + orchestrator on the server
    - max (s):     elapsed time of the slowest query (= total time for the batch)
    - p50/p95:     latency distribution across the N individual queries
    - If max ≈ p95: the system handled all N queries in parallel (good)
    - If max >> p50: queries were serialized or rate-limited somewhere
    - errors > 0:  Azure OpenAI 429, API limits, timeouts, or session failures
"""

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# ── Representative prompts (mix of agents and complexity) ─────────────────────

LOAD_PROMPTS = [
    # graph — simple
    ("Who am I in Microsoft 365?", ["graph"]),
    ("Show me my 5 most recent emails.", ["graph"]),
    ("What are my upcoming calendar events this week?", ["graph"]),
    # salesforce — simple + medium
    ("List 5 open opportunities in Salesforce.", ["salesforce"]),
    ("Find Salesforce accounts in Belgium, including their billing address.", ["salesforce"]),
    # smartsales — simple + medium
    ("List all SmartSales locations.", ["smartsales"]),
    ("Find SmartSales locations in Brussels.", ["smartsales"]),
    # onedrive-rag — simple
    ("How many vacation days do I get per year at EASI?", ["graph"]),
    # cross-system — hard
    ("Give me an overview of my upcoming meetings from Microsoft 365, related Salesforce opportunities, and SmartSales locations for the companies involved.", ["graph", "salesforce", "smartsales"]),
    # implicit-cross-system — hard
    ("Which of my recent email senders also have an active deal with us?", ["graph", "salesforce"]),
]

TOKEN_CACHE_FILE = Path(".load_test_tokens.json")


# ── Token helpers ─────────────────────────────────────────────────────────────


def _load_cached_tokens() -> tuple[str | None, str | None]:
    """Load tokens from cache file if it exists."""
    if TOKEN_CACHE_FILE.exists():
        try:
            data = json.loads(TOKEN_CACHE_FILE.read_text())
            return data.get("graph_token"), data.get("sf_token")
        except Exception:
            pass
    return None, None


def _save_cached_tokens(graph_token: str, sf_token: str) -> None:
    TOKEN_CACHE_FILE.write_text(json.dumps({
        "graph_token": graph_token,
        "sf_token": sf_token,
    }, indent=2))


def _resolve_tokens(args) -> tuple[str, str]:
    """Resolve graph_token and sf_token from args, env vars, or cache."""
    graph_token = args.graph_token or os.environ.get("GRAPH_TOKEN")
    sf_token = args.sf_token or os.environ.get("SF_TOKEN")

    if graph_token and sf_token:
        _save_cached_tokens(graph_token, sf_token)
        return graph_token, sf_token

    # Try cache
    cached_graph, cached_sf = _load_cached_tokens()
    graph_token = graph_token or cached_graph
    sf_token = sf_token or cached_sf

    if graph_token and sf_token:
        return graph_token, sf_token

    # Interactive auth via startup.py helpers
    print("No tokens found — authenticating interactively...")
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    import configparser
    from urllib.parse import urlparse
    from startup import authenticate, _resolve_sf_session

    config = configparser.ConfigParser()
    config.read("config.cfg")
    azure = config["azure"]
    sf_section = config["salesforce"] if config.has_section("salesforce") else {}

    if not graph_token:
        graph_token = authenticate(
            client_id=azure["clientId"],
            tenant_id=azure["tenantId"],
            scopes=azure["graphUserScopes"].split(),
            client_secret=azure.get("clientSecret", os.environ.get("CLIENT_SECRET", "")),
        )
        print(f"  Graph token obtained ({len(graph_token)} chars)")

    if not sf_token:
        sf_url = sf_section.get("mcpServerUrl", "http://localhost:8001/mcp")
        sf_token = _resolve_sf_session(sf_url)
        print(f"  SF token obtained ({len(sf_token)} chars)")

    _save_cached_tokens(graph_token, sf_token)
    return graph_token, sf_token


# ── HTTP session management ──────────────────────────────────────────────────






# ── Simulated user (own httpx client → own sticky cookie → own replica) ──────


class _SimulatedUser:
    """One simulated user with its own HTTP client, sticky cookie, and session."""

    def __init__(self, base_url: str, timeout: float):
        import httpx
        self.base_url = base_url
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(timeout))
        self.session_id: str | None = None

    async def establish_affinity(self):
        """GET / to receive a sticky session cookie from the load balancer."""
        try:
            await self.client.get(f"{self.base_url}/")
        except Exception:
            pass

    async def create_session(self, graph_token: str, sf_token: str,
                             retries: int = 3) -> bool:
        """Create a session on the replica this client is pinned to."""
        for attempt in range(retries):
            try:
                resp = await self.client.post(
                    f"{self.base_url}/api/sessions",
                    json={"graph_token": graph_token, "sf_token": sf_token},
                )
                if resp.status_code == 503 and attempt < retries - 1:
                    await asyncio.sleep(2 ** attempt)
                    continue
                resp.raise_for_status()
                data = resp.json()
                if not data.get("ready"):
                    return False
                self.session_id = data["session_id"]
                return True
            except Exception:
                if attempt < retries - 1:
                    await asyncio.sleep(2 ** attempt)
        return False

    async def chat(self, prompt: str) -> dict:
        """Send a chat request and measure latency."""
        t0 = time.perf_counter()
        error = None
        tokens = {}

        try:
            async with self.client.stream(
                "POST",
                f"{self.base_url}/api/chat",
                json={"session_id": self.session_id, "message": prompt},
            ) as resp:
                if resp.status_code != 200:
                    error = f"HTTP {resp.status_code}"
                    await resp.aread()
                    error += f": {resp.text[:200]}"
                else:
                    async for line in resp.aiter_lines():
                        if not line.startswith("data: "):
                            continue
                        try:
                            event = json.loads(line[6:])
                        except json.JSONDecodeError:
                            continue
                        if event.get("type") == "done":
                            tokens = event.get("tokens", {})
                        elif event.get("type") == "error":
                            error = event.get("message", "unknown error")
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"

        return {
            "latency": time.perf_counter() - t0,
            "success": error is None,
            "error": error,
            "tokens": tokens,
        }

    async def cleanup(self):
        """Delete session and close HTTP client."""
        if self.session_id:
            try:
                await self.client.delete(
                    f"{self.base_url}/api/sessions/{self.session_id}")
            except Exception:
                pass
        await self.client.aclose()


# ── Core runner ───────────────────────────────────────────────────────────────


async def _run_level(users: list[_SimulatedUser], n: int) -> dict:
    """Fire n queries simultaneously, each user on its own client/replica."""
    prompts = [LOAD_PROMPTS[i % len(LOAD_PROMPTS)][0] for i in range(n)]

    t_wall = time.perf_counter()
    raw = await asyncio.gather(
        *[user.chat(prompt) for user, prompt in zip(users, prompts)],
        return_exceptions=True,
    )
    wall = time.perf_counter() - t_wall

    latencies, errors = [], []
    for r in raw:
        if isinstance(r, Exception):
            errors.append(repr(r))
        elif r["success"]:
            latencies.append(r["latency"])
        else:
            errors.append(r["error"] or "unknown")

    def _pct(lst, p):
        if not lst:
            return float("nan")
        return sorted(lst)[max(0, int(p * len(lst)) - 1)]

    return {
        "concurrency": n,
        "n_ok":        len(latencies),
        "n_err":       len(errors),
        "wall":        wall,
        "avg":         statistics.mean(latencies) if latencies else float("nan"),
        "p50":         statistics.median(latencies) if latencies else float("nan"),
        "p95":         _pct(latencies, 0.95),
        "p99":         _pct(latencies, 0.99),
        "sample_errors": errors[:3],
    }


# ── Main sweep ────────────────────────────────────────────────────────────────


async def sweep(base_url: str, levels: list[int], repeats: int,
                graph_token: str, sf_token: str, timeout: float) -> list[dict]:
    """Run each concurrency level `repeats` times and return averaged results.

    Each simulated user gets its own httpx.AsyncClient with its own sticky
    session cookie, so users are distributed across container replicas — just
    like real browsers would be.
    """
    all_results = []

    for n in levels:
        rep_results = []
        for rep in range(repeats):
            print(f"  concurrency={n:>3}  rep={rep + 1}/{repeats}  creating {n} users ... ",
                  end="", flush=True)

            # Create users in batches to give containers time to scale up
            BATCH_SIZE = 10
            users: list[_SimulatedUser] = []
            for batch_start in range(0, n, BATCH_SIZE):
                batch_end = min(batch_start + BATCH_SIZE, n)
                batch = [_SimulatedUser(base_url, timeout)
                         for _ in range(batch_end - batch_start)]
                await asyncio.gather(*[u.establish_affinity() for u in batch])
                await asyncio.gather(
                    *[u.create_session(graph_token, sf_token) for u in batch],
                )
                users.extend(batch)
                if batch_start + BATCH_SIZE < n:
                    await asyncio.sleep(1)  # let containers scale

            ok_users_tmp = [u for u in users if u.session_id]
            failed = n - len(ok_users_tmp)

            # Log replica distribution (cookie values)
            cookies = [dict(u.client.cookies).get("acaAffinity", "?")
                       for u in ok_users_tmp]
            unique_cookies = len(set(cookies))
            replicas_note = f"{unique_cookies} cookie(s)" if unique_cookies <= 10 else f"{unique_cookies}"
            print(f"[{replicas_note}] ", end="", flush=True)

            results = [u.session_id is not None for u in users]
            ok_users = [u for u, ok in zip(users, results) if ok]
            failed = n - len(ok_users)
            if failed:
                print(f"({failed} session failures) ", end="", flush=True)
            if len(ok_users) < n * 0.5:
                print(f"only {len(ok_users)}/{n} sessions, skipping")
                await asyncio.gather(*[u.cleanup() for u in users])
                continue

            # Fire all chat requests concurrently
            result = await _run_level(ok_users, len(ok_users))
            rep_results.append(result)
            print(
                f"p50={result['p50']:.1f}s  p95={result['p95']:.1f}s  "
                f"max={result['wall']:.1f}s  err={result['n_err']}"
            )
            if result["sample_errors"]:
                for e in result["sample_errors"]:
                    print(f"           [error] {e[:120]}")

            # Cleanup all users
            await asyncio.gather(*[u.cleanup() for u in users])

        if not rep_results:
            continue

        def _avg_field(field):
            vals = [r[field] for r in rep_results if r[field] == r[field]]
            return statistics.mean(vals) if vals else float("nan")

        averaged = {
            "concurrency": n,
            "n_ok":   _avg_field("n_ok"),
            "n_err":  _avg_field("n_err"),
            "wall":   _avg_field("wall"),
            "avg":    _avg_field("avg"),
            "p50":    _avg_field("p50"),
            "p95":    _avg_field("p95"),
            "p99":    _avg_field("p99"),
        }
        all_results.append(averaged)

    return all_results


def _print_table(results: list[dict]) -> None:
    header = (f"{'Concurrency':>12}  {'avg (s)':>8}  {'p50 (s)':>8}  "
              f"{'p95 (s)':>8}  {'max (s)':>8}  {'errors':>7}  note")
    print("\n" + "=" * 80)
    print(header)
    print("-" * 80)

    baseline_wall = results[0]["wall"] if results else 1.0
    for r in results:
        parallelism = r["wall"] / baseline_wall if baseline_wall else 1.0
        note = ""
        if r["n_err"] > 0:
            note = "errors"
        elif parallelism < 1.4 and r["concurrency"] > 1:
            note = "parallel"
        elif parallelism > r["concurrency"] * 0.7:
            note = "serialized"
        print(
            f"{r['concurrency']:>12}  {r['avg']:>8.1f}  {r['p50']:>8.1f}  "
            f"{r['p95']:>8.1f}  {r['wall']:>8.1f}  {r['n_err']:>7.0f}  {note}"
        )
    print("=" * 80)
    print()
    print("Interpreting the 'note' column:")
    print("  parallel   — max time stayed flat -> system handled load in parallel")
    print("  serialized — max time grew with concurrency -> bottleneck")
    print("  errors     — rate limit hits (429) or timeouts")


def _log_mlflow(results: list[dict], version: str) -> None:
    try:
        import mlflow
        mlflow.set_tracking_uri("sqlite:///mlflow.db")
        mlflow.set_experiment("graphxmaf-load-test")
        with mlflow.start_run(run_name=version):
            mlflow.set_tag("version", version)
            mlflow.set_tag("test_type", "multi-user-http")
            for r in results:
                c = r["concurrency"]
                mlflow.log_metrics({
                    f"c{c}_p50":    r["p50"],
                    f"c{c}_p95":    r["p95"],
                    f"c{c}_max":   r["wall"],
                    f"c{c}_errors": r["n_err"],
                    f"c{c}_avg":    r["avg"],
                })
        print("Logged to MLflow. View: mlflow ui --backend-store-uri sqlite:///mlflow.db")
    except ImportError:
        print("mlflow not installed — skipping. pip install mlflow")


# ── Entry point ───────────────────────────────────────────────────────────────


def main():
    parser = argparse.ArgumentParser(
        description="Multi-user load test via HTTP against the UI server",
    )
    parser.add_argument("--url", default="http://localhost:8090",
                        help="Base URL of the UI server (default: http://localhost:8090)")
    parser.add_argument("--concurrency", type=int, nargs="+", default=[3, 5, 10, 50],
                        help="Concurrency levels to sweep (default: 3 5 10 50)")
    parser.add_argument("--repeats", type=int, default=2,
                        help="Repetitions per level (default: 2)")
    parser.add_argument("--graph-token", default=None,
                        help="Microsoft Graph access token (or set GRAPH_TOKEN env var)")
    parser.add_argument("--sf-token", default=None,
                        help="Salesforce session token (or set SF_TOKEN env var)")
    parser.add_argument("--mlflow", action="store_true",
                        help="Log results to MLflow")
    parser.add_argument("--version", default="load-test",
                        help="Label for the MLflow run (default: load-test)")
    parser.add_argument("--timeout", type=float, default=300,
                        help="Per-request timeout in seconds (default: 300)")
    args = parser.parse_args()

    print(f"Target: {args.url}")
    print(f"Concurrency levels: {args.concurrency}")
    print(f"Repeats per level: {args.repeats}")
    print()

    graph_token, sf_token = _resolve_tokens(args)
    print(f"Tokens ready (graph: {len(graph_token)} chars, sf: {len(sf_token)} chars)\n")

    print(f"Running multi-user sweep ...\n")
    results = asyncio.run(sweep(
        base_url=args.url.rstrip("/"),
        levels=args.concurrency,
        repeats=args.repeats,
        graph_token=graph_token,
        sf_token=sf_token,
        timeout=args.timeout,
    ))

    if results:
        _print_table(results)

    if args.mlflow and results:
        _log_mlflow(results, args.version)


if __name__ == "__main__":
    main()
