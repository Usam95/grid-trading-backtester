"""Exercise the Studio download against real archive files and HTTP routes."""

import asyncio
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import zipfile

import httpx
import pyarrow as pa
import pyarrow.parquet as pq

from backend.app import app
from backend.runtime_evidence import build_catalogue_bundle
from gridlab.runtime.evidence_archive import (
    EvidenceBundleDependency,
    EvidenceRetentionClass,
)


def test_runtime_bundle_download_is_bound_and_verified(tmp_path: Path, monkeypatch):
    catalogue = tmp_path / "catalogue.json"
    monkeypatch.setenv("GRIDLAB_EVIDENCE_CATALOGUE", str(catalogue))
    output = io.BytesIO()
    pq.write_table(pa.table({"sequence": [1, 2], "price": ["1.01", "1.02"]}), output)
    parquet = output.getvalue()
    digest = hashlib.sha256(parquet).hexdigest()
    dependency = EvidenceBundleDependency(
        schema_version="evidence-bundle-dependency/v1", content_identity="sha256:" + digest,
        schema_identity="fixture/v1", byte_length=len(parquet), checksum_sha256=digest,
        source_authority="fixture-journal", retention_class=EvidenceRetentionClass.SYSTEM_LIFE_AUTHORITATIVE,
        hold_status="clear", causal_complete=True, materialized=True,
    )
    row = build_catalogue_bundle(
        entry_id="fixture", destination=tmp_path, bundle_kind="fixture", source_authority="fixture-journal",
        created_at=datetime.now(timezone.utc), completeness="complete",
        dependencies=[dependency], files={digest + ".parquet": parquet},
    )
    archive = tmp_path / (row["sha256"] + ".zip")
    catalogue.write_text(json.dumps([row]), encoding="utf-8")
    objects = tmp_path / "objects"
    objects.mkdir()
    (objects / (digest + ".parquet")).write_bytes(parquet)
    recipe = dict(id="second", bundle_kind="fixture", source_authority="fixture-journal",
                  created_at="2026-01-01T00:00:00+00:00", completeness="complete",
                  dependencies=[asdict(dependency)])
    (tmp_path / "recipes.json").write_text(json.dumps([recipe]), encoding="utf-8")

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            listing = await client.get("/api/studio/runtime-evidence/bundles")
            assert listing.json() == [row]
            url = "/api/studio/runtime-evidence/bundles/fixture/download"
            response = await client.get(url, params={"sha256": row["sha256"]})
            assert response.status_code == 200
            assert response.headers["x-evidence-sha256"] == hashlib.sha256(response.content).hexdigest()
            with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
                assert bundle.read(digest + ".parquet") == parquet
            assert (await client.get(url, params={"sha256": "0" * 64})).status_code == 409
            assert (await client.get(url.replace("fixture/", "missing/"), params={"sha256": row["sha256"]})).status_code == 404
            recipes = (await client.get("/api/studio/runtime-evidence/recipes")).json()
            assert len(recipes) == 1 and recipes[0]["id"] == "second"
            build_url = "/api/studio/runtime-evidence/recipes/second/build"
            assert (await client.post(build_url, params={"sha256": "0" * 64})).status_code == 409
            built = await client.post(build_url, params={"sha256": recipes[0]["sha256"]})
            assert built.status_code == 200
            assert (await client.post(build_url, params={"sha256": recipes[0]["sha256"]})).json() == built.json()
            download = await client.get("/api/studio/runtime-evidence/bundles/second/download", params={"sha256": built.json()["sha256"]})
            assert download.status_code == 200
            assert hashlib.sha256(download.content).hexdigest() == built.json()["sha256"]
            archive.write_bytes(b"corrupt")
            assert (await client.get(url, params={"sha256": row["sha256"]})).status_code == 409

    asyncio.run(exercise())
