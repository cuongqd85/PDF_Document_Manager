"""v1.4.0 Contract & Live Node.js Execution Tests for cloudflare_proxy/ (T7, T13, T14, T16)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PROXY_DIR = REPO_ROOT / "cloudflare_proxy"


def test_t7_cloudflare_proxy_files_and_wrangler_contract() -> None:
    worker_js = (PROXY_DIR / "worker.js").read_text(encoding="utf-8")
    wrangler_toml = (PROXY_DIR / "wrangler.toml").read_text(encoding="utf-8")
    deploy_md = (PROXY_DIR / "DEPLOY.md").read_text(encoding="utf-8")

    # Verify zero hardcoded API keys and mandatory SQLite Durable Object setup (no KV Free limit trap!)
    assert "AIzaSy" not in worker_js and "gsk_" not in worker_js.replace("/gsk_[", "")
    assert 'new_sqlite_classes = ["QuotaLimiterDO"]' in wrangler_toml
    assert 'DAILY_CLIENT_LIMIT = "50"' in wrangler_toml
    assert 'DAILY_IP_LIMIT = "300"' in wrangler_toml
    assert 'GLOBAL_DAILY_LIMIT = "2000"' in wrangler_toml
    assert 'MAX_BODY_BYTES = "262144"' in wrangler_toml
    assert 'TOTAL_DEADLINE_MS = "45000"' in wrangler_toml
    assert 'MAX_REFUNDS_PER_IP = "5"' in wrangler_toml
    assert "kv_namespaces" not in wrangler_toml
    assert "wrangler secret put IP_HASH_PEPPER" in deploy_md
    assert "floor(0.8 * SUM(upstream_RPD))" in deploy_md


def test_t13_t14_t16_node_live_verification_of_worker_logic(tmp_path: Path) -> None:
    node_exe = shutil.which("node")
    if not node_exe:
        pytest.skip("Node.js không có trong PATH")

    worker_src = (PROXY_DIR / "worker.js").read_text(encoding="utf-8")
    # Strip Cloudflare Workers runtime import line so standalone Node.js v26 can run exported pure logic + DO class
    clean_src = worker_src.replace(
        'import { DurableObject } from "cloudflare:workers";',
        "class DurableObject { constructor(ctx, env) { this.ctx = ctx; this.env = env; } }",
    )
    mod_file = tmp_path / "worker_testable.mjs"
    mod_file.write_text(clean_src, encoding="utf-8")

    harness = tmp_path / "run_checks.mjs"
    harness.write_text(
        f"""
import assert from "node:assert/strict";
import {{ ipBucket, validateImage, readBoundedText, QuotaLimiterDO }} from {json.dumps(mod_file.as_uri())};

// T16: Canonical IPv6 /64 expansion & IPv4-mapped normalization
assert.equal(ipBucket("2001:db8::1"), ipBucket("2001:0db8:0:0:ffff::2"));
assert.equal(ipBucket("2001:db8::1"), "2001:0db8:0000:0000::/64");
assert.equal(ipBucket("::ffff:192.0.2.1"), "192.0.2.1");

// B1: Prefix-only image validation & bounded body stream
assert.throws(() => validateImage("AAAA" + "A".repeat(20), "image/jpeg", 240000), {{ status: 415 }});
assert.throws(() => validateImage("/9j/" + "A".repeat(250000), "image/jpeg", 240000), {{ status: 413 }});
validateImage("/9j/" + "A".repeat(16), "image/jpeg", 240000);

const bigStream = new ReadableStream({{
  start(c) {{
    c.enqueue(new Uint8Array(150000));
    c.enqueue(new Uint8Array(150000));
    c.close();
  }}
}});
await assert.rejects(() => readBoundedText(new Request("https://x.test", {{ method: "POST", body: bigStream, duplex: "half" }}), 262144), {{ status: 413 }});

// T13 / T14 / B2 / B6: Atomic SQLite-like in-memory QuotaLimiterDO reserve (2-tier 50/client, 300/IP) + bounded refund
class MockSql {{
  constructor() {{ this.rows = new Map(); }}
  exec(query, ...args) {{
    const q = query.trim();
    if (q.startsWith("CREATE TABLE")) return {{ toArray: () => [] }};
    if (q.startsWith("SELECT day, n, minute, rpm")) {{
      const r = this.rows.get(args[0]);
      return {{ toArray: () => (r ? [r] : []) }};
    }}
    if (q.startsWith("SELECT n, refunds")) {{
      const r = this.rows.get(args[0]);
      return {{ toArray: () => (r && r.day === args[1] ? [r] : []) }};
    }}
    if (q.startsWith("INSERT INTO q")) {{
      const [k, day, minute] = args;
      const cur = this.rows.get(k);
      if (!cur) this.rows.set(k, {{ k, day, n: 1, refunds: 0, minute, rpm: 1 }});
      else {{
        cur.n = cur.day === day ? cur.n + 1 : 1;
        cur.refunds = cur.day === day ? cur.refunds : 0;
        cur.rpm = cur.minute === minute ? cur.rpm + 1 : 1;
        cur.day = day;
        cur.minute = minute;
      }}
      return {{ toArray: () => [] }};
    }}
    if (q.includes("refunds = refunds + 1")) {{
      const cur = this.rows.get(args[0]);
      if (cur && cur.n > 0) {{ cur.n -= 1; cur.refunds += 1; }}
      return {{ toArray: () => [] }};
    }}
    return {{ toArray: () => [] }};
  }}
}}

const ctx = {{ storage: {{ sql: new MockSql(), getAlarm: async () => Date.now() + 60000, setAlarm: async () => {{}} }} }};
const limiter = new QuotaLimiterDO(ctx, {{}});
const baseNow = Date.UTC(2026, 11, 6, 10, 0, 0);
let passed = 0;
for (let i = 0; i < 60; i++) {{
  // Advance minute every 5 calls so RPM (8/min) doesn't block before checking daily limit 50!
  const now = baseNow + Math.floor(i / 5) * 65000;
  const r = limiter.reserve("cid_hash_1", "2026-12-06", 50, 8, now);
  if (r.ok) passed++;
}}
assert.equal(passed, 50);

// IP bucket allows up to 300/day across multiple client IDs
let ipPassed = 0;
for (let i = 0; i < 310; i++) {{
  const now = baseNow + Math.floor(i / 20) * 65000;
  const r = limiter.reserve("ip_hash_office", "2026-12-06", 300, 24, now);
  if (r.ok) ipPassed++;
}}
assert.equal(ipPassed, 300);

// T14: Refund capped strictly at maxRefunds = 5
let refunded = 0;
for (let i = 0; i < 20; i++) {{
  if (limiter.refund("ip_hash_office", "2026-12-06", 5, false)) refunded++;
}}
assert.equal(refunded, 5);
console.log("NODE_WORKER_CHECKS_OK");
""",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [node_exe, str(harness)],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, f"Node harness failed:\n{proc.stdout}\n{proc.stderr}"
    assert "NODE_WORKER_CHECKS_OK" in proc.stdout
