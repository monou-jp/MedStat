#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 門王 (https://monou.jp/)
"""MedStat CGI エントリポイント（Apache などの CGI で動かす場合）

設定は環境変数で行います（.htaccess の SetEnv など）。詳しくは docs/install.md の「CGI で動かす」を参照。
"""
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from bottle import run  # noqa: E402
from medstat.config import init_app  # noqa: E402

if __name__ == "__main__":
    run(app=init_app(), server="cgi")
