#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 門王 (https://monou.jp/)
"""MedStat 起動・コマンドライン

  python run.py local            担当者PCで起動（ログイン不要・ブラウザ自動起動・自PCからのみ接続可）
  python run.py server           院内LANサーバーとして起動（ログイン必須）
  python run.py pdf 2026-09      月報PDFを作成（サーバーを起動せずに作れます）
  python run.py daily-pdf 2026-10-16 [2026-10-18]  日報PDF（期間指定可）
  python run.py annual-pdf 2025  年報PDFを作成
  python run.py import dip 日報入院.csv（dip/dnb/dop=日報, ip/nb/op=月報, mi, cv）
  python run.py backup           データベースのバックアップを backups/ に作成
  python run.py restore FILE     バックアップから復元（サーバー停止中に実行）
  python run.py adduser NAME --role admin|editor|viewer   ユーザー追加・パスワード再設定
  python run.py demo             デモデータを投入（既存の病棟・診療科・実績は消えます）
"""
import argparse
import datetime
import getpass
import os
import shutil
import sqlite3
import sys
import threading
import webbrowser

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from medstat import __version__  # noqa: E402
from medstat.models import init_db, db, User, InpatientRecord  # noqa: E402

LOOPBACK = ("127.0.0.1", "localhost", "::1")


def db_path(args):
    from medstat.config import DB_PATH
    return os.path.abspath(args.db or DB_PATH)


def open_db(args):
    path = db_path(args)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    init_db(path)
    return path


def serve(args, mode):
    from medstat import web
    from medstat.auth import ensure_admin
    host = args.host or ("127.0.0.1" if mode == "local" else "0.0.0.0")
    port = args.port or (8765 if mode == "local" else 8080)
    if mode == "local" and host not in LOOPBACK:
        sys.exit("担当者PCモード（ログインなし）は他のPCから接続できるようにはできません。\n"
                 "院内で共有する場合は  python run.py server  を使ってください。")
    path = open_db(args)
    web.CONFIG.update(mode=mode, db_path=path)
    print(f"MedStat {__version__} を起動しました（{'担当者PCモード' if mode == 'local' else 'サーバーモード'}）")
    print(f"  データ: {path}")
    if mode == "server":
        pw = ensure_admin(os.environ.get("MEDSTAT_ADMIN_PASSWORD"))
        if pw and not os.environ.get("MEDSTAT_ADMIN_PASSWORD"):
            print("  ★ 初期管理者を作成しました  ユーザー名: admin  パスワード:", pw)
            print("    ログイン後すぐに右上のメニューからパスワードを変更してください。")
        elif pw:
            print("  ★ 初期管理者 admin を MEDSTAT_ADMIN_PASSWORD のパスワードで作成しました")
        print(f"  院内の他のPCからは http://<このPCのIPアドレス>:{port}/ で接続します")
    url = f"http://127.0.0.1:{port}/"
    print(f"  ブラウザ: {url}   （終了は Ctrl+C）")
    if mode == "local" and not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    try:
        from waitress import serve as wserve
        kw = {}
        if args.trusted_proxy:
            kw.update(trusted_proxy=args.trusted_proxy, trusted_proxy_headers="x-forwarded-for x-forwarded-proto",
                      clear_untrusted_proxy_headers=True)
        wserve(web.app, host=host, port=port, threads=8, _quiet=True, **kw)
    except ImportError:
        from bottle import run
        run(web.app, host=host, port=port, quiet=True)


def _check_sqlite(path):
    """MedStat のバックアップとして読めるか確認"""
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            ok = con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            con.close()
    except sqlite3.Error as e:
        return f"SQLite のファイルとして読めません（{e}）"
    if not ok:
        return "ファイルが壊れています（integrity_check に失敗）"
    if not {"setting", "ward", "department", "inpatientrecord"} <= tables:
        return "MedStat のデータファイルではありません"
    return None


def main():
    ap = argparse.ArgumentParser(description="MedStat 病院統計システム")
    ap.add_argument("--db", help="データベースファイルのパス（既定: data/medstat.db または環境変数 MEDSTAT_DB）")
    ap.add_argument("--version", action="version", version=f"MedStat {__version__}")
    sub = ap.add_subparsers(dest="cmd")
    for name in ("local", "server"):
        p = sub.add_parser(name)
        p.add_argument("--host")
        p.add_argument("--port", type=int)
        p.add_argument("--no-browser", action="store_true")
        p.add_argument("--trusted-proxy", help="リバースプロキシの IP（X-Forwarded-* を信頼する。server モード向け）")
    p = sub.add_parser("pdf")
    p.add_argument("ym", help="例: 2021-10")
    p.add_argument("-o", "--out")
    p.add_argument("--pages", help="inpatient,outpatient,movement,kpi,trend,custom から選択（カンマ区切り）")
    p.add_argument("--orient", choices=["portrait", "landscape"], help="用紙の向き（縦/横）。省略時は設定値")
    p = sub.add_parser("daily-pdf")
    p.add_argument("start")
    p.add_argument("end", nargs="?")
    p.add_argument("-o", "--out")
    p.add_argument("--orient", choices=["portrait", "landscape"])
    p.add_argument("--no-charts", action="store_true", help="グラフを付けない")
    p = sub.add_parser("annual-pdf")
    p.add_argument("fy", type=int)
    p.add_argument("-o", "--out")
    p.add_argument("--orient", choices=["portrait", "landscape"])
    p = sub.add_parser("import")
    p.add_argument("kind", choices=["dip", "dnb", "dop", "ip", "nb", "op", "mi", "cv"])
    p.add_argument("file")
    p.add_argument("--auto-create", action="store_true")
    p = sub.add_parser("backup")
    p.add_argument("-o", "--outdir", default=os.path.join(BASE, "backups"))
    p.add_argument("--keep", type=int, default=30, help="残す世代数")
    p = sub.add_parser("restore")
    p.add_argument("file", help="復元するバックアップ（.db）")
    p.add_argument("--yes", action="store_true")
    p = sub.add_parser("adduser")
    p.add_argument("username")
    p.add_argument("--role", default="viewer", choices=["admin", "editor", "viewer"])
    p = sub.add_parser("demo")
    p.add_argument("--yes", action="store_true")
    args = ap.parse_args()

    if args.cmd in ("local", "server"):
        return serve(args, args.cmd)
    if args.cmd is None:
        ap.print_help()
        print("\n→ まずは  python run.py local  で起動してください。")
        return
    if args.cmd == "restore":
        return restore(args)
    open_db(args)
    if args.cmd == "pdf":
        from medstat.calc import Store
        from medstat import pdfreport
        from medstat.util import valid_ym
        if not valid_ym(args.ym):
            sys.exit("年月は YYYY-MM で指定してください")
        st = Store()
        pages = args.pages.split(",") if args.pages else None
        out = args.out or f"{st.s.get('hospital_name')}_月報_{args.ym}.pdf"
        with open(out, "wb") as f:
            f.write(pdfreport.monthly_pdf(st, args.ym, pages=pages, orient=args.orient))
        print("作成しました:", os.path.abspath(out))
    elif args.cmd == "daily-pdf":
        from medstat.calc import Store
        from medstat import pdfreport
        from medstat.util import date_range, valid_date
        if not valid_date(args.start) or (args.end and not valid_date(args.end)):
            sys.exit("日付は YYYY-MM-DD で指定してください")
        st = Store()
        dates = date_range(args.start, args.end or args.start)
        if not dates:
            sys.exit("期間が正しくありません")
        out = args.out or f"{st.s.get('hospital_name')}_日報_{dates[0]}" + (f"_{dates[-1]}" if len(dates) > 1 else "") + ".pdf"
        with open(out, "wb") as f:
            f.write(pdfreport.daily_pdf(st, dates, orient=args.orient, charts=False if args.no_charts else None))
        print("作成しました:", os.path.abspath(out))
    elif args.cmd == "annual-pdf":
        from medstat.calc import Store
        from medstat import pdfreport
        st = Store()
        out = args.out or f"{st.s.get('hospital_name')}_年報_{args.fy}年度.pdf"
        with open(out, "wb") as f:
            f.write(pdfreport.annual_pdf(st, args.fy, orient=args.orient))
        print("作成しました:", os.path.abspath(out))
    elif args.cmd == "import":
        from medstat.csvio import import_csv
        with open(args.file, "rb") as f:
            res = import_csv(args.kind, f.read(), auto_create=args.auto_create)
        print(f"取込 {res['ok']} 行 / スキップ {res['skipped']} 行  対象: {', '.join(res['periods'][:10])}")
        if args.kind == "dip" and res["periods"]:
            from medstat.calc import Store
            from medstat.daily import recalc_census_forward
            recalc_census_forward(Store(), res["periods"][0])
        for e in res["errors"]:
            print("  ", e)
    elif args.cmd == "backup":
        os.makedirs(args.outdir, exist_ok=True)
        out = os.path.join(args.outdir, f"medstat_{datetime.datetime.now():%Y%m%d_%H%M%S}.db")
        db.execute_sql("VACUUM INTO ?", (out,))
        files = sorted(f for f in os.listdir(args.outdir) if f.startswith("medstat_") and f.endswith(".db"))
        if args.keep > 0:
            for old in files[:-args.keep]:
                os.remove(os.path.join(args.outdir, old))
        print("バックアップしました:", out)
    elif args.cmd == "adduser":
        from medstat.auth import hash_password, password_problem
        pw = getpass.getpass("パスワード（8文字以上）: ")
        prob = password_problem(pw, args.username)
        if prob:
            sys.exit(prob)
        if getpass.getpass("もう一度入力してください: ") != pw:
            sys.exit("パスワードが一致しません")
        u = User.get_or_none(User.username == args.username)
        if u:
            u.pw_hash, u.role, u.active = hash_password(pw), args.role, True
            u.save()
            print(f"ユーザー {args.username} を更新しました（権限: {args.role}）")
        else:
            User.create(username=args.username, pw_hash=hash_password(pw), role=args.role)
            print(f"ユーザー {args.username} を作成しました（権限: {args.role}）")
    elif args.cmd == "demo":
        if InpatientRecord.select().exists() and not args.yes:
            if input("既存のデータ（病棟・診療科・実績・目標）を消してデモデータを入れます。よろしいですか？ [y/N] ").lower() != "y":
                return
        from medstat.demo import load_demo
        r = load_demo()
        print(f"デモデータ（架空の「サンプル総合病院」）を投入しました。月報 {r['start']}〜、"
              f"日報 {r['ref']}-01〜{r['until']}（{r['ref']} は締め・レセ修正・確定済み、{r['current']} は入力中）。")


def restore(args):
    src = os.path.abspath(args.file)
    dst = db_path(args)
    if not os.path.isfile(src):
        sys.exit(f"ファイルがありません: {src}")
    prob = _check_sqlite(src)
    if prob:
        sys.exit(prob)
    if src == dst:
        sys.exit("復元元と復元先が同じファイルです")
    if not args.yes:
        print(f"復元先: {dst}")
        if input("MedStat を停止してから実行してください。現在のデータを置き換えます。よろしいですか？ [y/N] ").lower() != "y":
            return
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.exists(dst):
        keep = f"{os.path.splitext(dst)[0]}.before_restore_{datetime.datetime.now():%Y%m%d_%H%M%S}.db"
        con = sqlite3.connect(dst)   # WAL に残っている更新も含めて退避する
        try:
            con.execute("VACUUM INTO ?", (keep,))
        finally:
            con.close()
        print("現在のデータを退避しました:", keep)
    for ext in ("-wal", "-shm"):
        if os.path.exists(dst + ext):
            os.remove(dst + ext)
    shutil.copy2(src, dst)
    init_db(dst)
    print("復元しました:", dst)


if __name__ == "__main__":
    main()
