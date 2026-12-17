# SPDX-License-Identifier: AGPL-3.0-or-later
"""全画面・全帳票が例外なく表示できることの確認"""
import pytest

GET_PATHS = [
    "/", "/?ym=2026-09", "/report", "/report/2026-09", "/report/2026-10", "/report/2026-09/pdf",
    "/report/2026-09/pdf?orient=landscape", "/annual", "/annual/2025", "/annual/2025/pdf", "/annual/2025/csv",
    "/daily", "/daily/2026-10-01/2026-10-03", "/day", "/day/2026-10-16", "/day/2026-10-16/pdf",
    "/day/2026-10-16/pdf?orient=landscape&charts=0", "/days/pdf?from=2026-10-14&to=2026-10-16",
    "/month", "/month/2026-09", "/month/2026-10", "/month/2026-09/edit", "/month/2026-10/edit",
    "/analysis", "/analysis?metric=op_total&key=d-1", "/analysis?metric=occupancy&key=w-1&months=24",
    "/data", "/data/export/dip?from=2026-10-01&to=2026-10-16", "/data/export/ip?from=2025-04&to=2026-09",
    "/data/export/cv", "/data/export/mi", "/data/template/dip", "/data/template/op", "/data/backup",
    "/data/settings.json", "/settings", "/settings?tab=rules", "/settings?tab=wards", "/settings?tab=depts",
    "/settings?tab=beds", "/settings?tab=targets", "/settings?tab=custom", "/settings?tab=users", "/help",
]


@pytest.mark.parametrize("path", GET_PATHS)
def test_get_pages(local_client, path):
    r = local_client.get(path)
    assert r.status in (200, 302, 303), (path, r.status, r.text[:500])
    if path.endswith("pdf") or "/pdf?" in path:
        assert r.body.startswith(b"%PDF"), path
