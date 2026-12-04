"""Dynamic QR lifecycle and analytics tests."""

from datetime import datetime, timedelta, timezone

from conftest import new_client, post_form, register_user


def _create_dynamic(client, destination="example.com/fest"):
    return post_form(
        client,
        "/dynamic/create",
        {
            "title": "Fest Poster",
            "destination_url": destination,
            "foreground": "#111827",
            "background": "#ffffff",
            "size": "512",
        },
        page="/dynamic",
    )


def _only_code(fake):
    return next(iter(fake.dynamic_links))


def test_dynamic_create_and_scan_redirect(client, fake):
    register_user(client)
    scanner = new_client()

    assert scanner.get("/r/unknown1").status_code == 404
    assert _create_dynamic(client).status_code == 302

    code = _only_code(fake)
    link = fake.dynamic_links[code]
    qr_document = fake.qr_codes[link["qr_id"]]
    assert qr_document["payload"].endswith(f"/r/{code}")
    assert link["destination_url"] == "https://example.com/fest"

    scan = scanner.get(f"/r/{code}")
    assert scan.status_code == 302
    assert scan.headers["Location"] == "https://example.com/fest"
    assert scan.headers["Cache-Control"] == "no-store"
    assert fake.dynamic_links[code]["scan_count"] == 1
    assert len(fake.scans[code]) == 1
    # Privacy: the scan event stores ONLY its timestamp.
    assert set(fake.scans[code][0].keys()) == {"scanned_at"}


def test_edit_destination_keeps_same_qr_and_disabled_blocks_scan(client, fake):
    register_user(client)
    scanner = new_client()
    _create_dynamic(client)
    code = _only_code(fake)
    qr_id = fake.dynamic_links[code]["qr_id"]
    original_payload = fake.qr_codes[qr_id]["payload"]

    post_form(client, f"/dynamic/{code}/destination",
              {"destination_url": "https://newsite.example.com"}, page="/dynamic")
    scan = scanner.get(f"/r/{code}")
    assert scan.headers["Location"] == "https://newsite.example.com"
    assert fake.qr_codes[qr_id]["payload"] == original_payload  # QR never changes

    post_form(client, f"/dynamic/{code}/toggle", page="/dynamic")
    assert scanner.get(f"/r/{code}").status_code == 410

    post_form(client, f"/dynamic/{code}/toggle", page="/dynamic")
    assert scanner.get(f"/r/{code}").status_code == 302


def test_corrupt_destination_never_redirects(client, fake):
    register_user(client)
    scanner = new_client()
    _create_dynamic(client)
    code = _only_code(fake)
    fake.dynamic_links[code]["destination_url"] = "javascript:alert(1)"
    assert scanner.get(f"/r/{code}").status_code == 502


def test_other_user_cannot_manage_dynamic_qr(client, fake):
    register_user(client)
    _create_dynamic(client)
    code = _only_code(fake)

    other = new_client()
    register_user(other, name="Other", email="other@example.com")

    assert post_form(other, f"/dynamic/{code}/destination",
                     {"destination_url": "https://evil.example"}, page="/dynamic").status_code == 404
    assert post_form(other, f"/dynamic/{code}/toggle", page="/dynamic").status_code == 404
    assert post_form(other, f"/dynamic/{code}/delete", page="/dynamic").status_code == 404
    assert code in fake.dynamic_links


def test_delete_dynamic_removes_link_qr_blob_and_scans(client, fake):
    register_user(client)
    scanner = new_client()
    _create_dynamic(client)
    code = _only_code(fake)
    qr_id = fake.dynamic_links[code]["qr_id"]
    storage_path = fake.qr_codes[qr_id]["storage_path"]
    scanner.get(f"/r/{code}")

    assert post_form(client, f"/dynamic/{code}/delete", page="/dynamic").status_code == 302
    assert code not in fake.dynamic_links
    assert qr_id not in fake.qr_codes
    assert storage_path not in fake.blobs
    assert code not in fake.scans
    assert scanner.get(f"/r/{code}").status_code == 404


def test_analytics_counts_chart_data_and_isolation(client, fake):
    register_user(client)
    scanner = new_client()
    _create_dynamic(client)
    code = _only_code(fake)

    for _ in range(3):
        scanner.get(f"/r/{code}")
    now = datetime.now(timezone.utc)
    fake.scans[code] += [
        {"scanned_at": now - timedelta(days=1)},
        {"scanned_at": now - timedelta(days=40)},
    ]
    fake.dynamic_links[code]["scan_count"] = 5

    page = client.get("/analytics")
    assert page.status_code == 200
    assert b"Fest Poster" in page.data

    detail = client.get(f"/analytics?code={code}")
    assert detail.status_code == 200
    assert b"Scans per day" in detail.data

    other = new_client()
    register_user(other, name="Other", email="other@example.com")
    assert other.get(f"/analytics?code={code}").status_code == 404
    assert b"Fest Poster" not in other.get("/analytics").data


def test_daily_scan_counts_last_30_days():
    from app import _daily_scan_counts

    now = datetime.now(timezone.utc)
    chart = _daily_scan_counts(
        [now, now, now - timedelta(days=1), now - timedelta(days=40)], days=30
    )
    assert len(chart) == 30
    assert chart[-1]["count"] == 2
    assert chart[-2]["count"] == 1
    assert sum(day["count"] for day in chart) == 3  # 40-day-old scan excluded
