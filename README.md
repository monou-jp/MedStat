# MedStat — 病院統計・患者数報告システム

[![CI](https://github.com/monou-jp/MedStat/actions/workflows/ci.yml/badge.svg)](https://github.com/monou-jp/MedStat/actions/workflows/ci.yml)
[![License: AGPL v3+](https://img.shields.io/badge/License-AGPL_v3%2B-blue.svg)](LICENSE)

**日報を毎日入力し、その積み上げで月報・年報を作る**、病院向けの患者数統計システムです。
病棟×診療科の入退院・在院数、新生児、診療科別外来を入力すると、日報・月報・年報の PDF、ダッシュボード、
傾向分析（季節調整つき管理図・トレンド・年度末の着地予測）まで作れます。

```
日報（毎日・休日分はまとめて）──積み上げ──▶ 月報（速報）──月次締め・レセ修正──▶ 月報（確定公開）──▶ 年報（確定）
```

- **担当者 PC だけで使う**（ログイン不要）… ダブルクリックで起動し、PDF を作って配布
- **院内 LAN のサーバーにする**（ログイン・権限・操作ログ）… 各部署がブラウザで閲覧
- データは SQLite の 1 ファイル（`data/medstat.db`）。移行・バックアップはファイルのコピーだけ
- **インターネット接続は不要**（画面の CSS／グラフライブラリも同梱）。扱うのは集計値のみで、患者個人の情報は入りません

> [!IMPORTANT]
> MedStat は院内 LAN での利用を前提にしています。インターネットへ直接公開しないでください。
> 統計値の正しさは、病院ごとのカウントルール設定と入力内容に依存します。報告に使う前に、必ず従来の集計結果と突き合わせてください。

## 主な機能

| 分類 | 内容 |
|---|---|
| 入力 | 日報（病棟×診療科の入院・転科・転棟・退院・死亡・同日入退院、新生児、診療科別外来）。休日分のまとめ入力、Excel からの貼り付け、在院数の自動計算、入力チェック |
| 帳票 | 日報・月報・年報の PDF（A4 縦／横、グラフつき）、CSV 出力 |
| 月次運用 | 月次締め → レセ等による修正 → 確定公開、または「日報を常に正」とする運用を選択 |
| 指標 | 病床稼働率・利用率、平均在院日数、病床回転数、死亡退院率、外来 1 日平均、初診率、紹介率・逆紹介率、目標達成率、独自指標 |
| 分析 | 季節調整つき管理図、連続ルール、回帰トレンド、年度末の着地予測、年度重ね合わせグラフ |
| 設定 | 病棟・診療科・病床数の変更履歴、カウントルール（稼働率の分子、死亡・同日入退院・新生児の扱い等）、外来診療日カレンダー、目標値 |
| 運用 | ユーザーと権限（管理者／入力担当／閲覧のみ）、操作ログ、CSV 取込、バックアップ／復元 |

画面の詳しい使い方は [利用ガイド](docs/user-guide.md) を参照してください。

## すぐに試す

必要なもの: **Python 3.10 以上**（Windows / macOS / Linux）

### Windows

1. [Python](https://www.python.org/downloads/) をインストール（インストーラーで「Add python.exe to PATH」にチェック）
2. このリポジトリを ZIP でダウンロードして展開（または `git clone https://github.com/monou-jp/MedStat.git`）
3. `start_local.bat` をダブルクリック → 初回は自動でセットアップされ、ブラウザが開きます

### macOS / Linux

```sh
git clone https://github.com/monou-jp/MedStat.git
cd MedStat
./start_local.sh
```

### デモデータで動きを見る

架空の「サンプル総合病院（デモ）」（4病棟168床・13診療科、約4年分）のデータを入れて試せます。

```sh
python run.py demo      # （.venv を使う場合は .venv/Scripts/python や .venv/bin/python）
python run.py local
```

> [!WARNING]
> `demo` は既存の病棟・診療科・実績・目標を消します。本番データの入った環境では実行しないでください。

## 院内サーバーとして使う

```sh
python run.py server            # ポート 8080。初回は管理者 admin のパスワードが表示されます
```

他の PC から `http://<サーバーのIPアドレス>:8080/` に接続します。常駐化、HTTPS（リバースプロキシ）、
Apache の CGI で動かす方法、バックアップの自動化は [導入・運用ガイド](docs/install.md) を参照してください。

## コマンド一覧

```
python run.py local                         担当者PCモード  http://127.0.0.1:8765/
python run.py server [--port 8080]          サーバーモード（ログイン必須）
python run.py demo                          デモデータ投入
python run.py pdf 2026-09                   月報PDF（--orient portrait|landscape, --pages ...）
python run.py daily-pdf 2026-10-16 [終了日]  日報PDF（--no-charts）
python run.py annual-pdf 2025               年報PDF
python run.py import dip 日報入院.csv        CSV取込（dip/dnb/dop=日報, ip/nb/op=月報, mi, cv）
python run.py adduser yamada --role editor  ユーザー追加・パスワード再設定
python run.py backup [--keep 30]            バックアップ（backups/ に世代管理）
python run.py restore backups/xxx.db        バックアップから復元（停止中に実行）
python run.py --version
```

すべてのコマンドで `--db パス` により別のデータファイルを指定できます（例: 複数病院の切り替え）。

## ドキュメント

| 文書 | 内容 |
|---|---|
| [docs/install.md](docs/install.md) | インストール、サーバー運用、HTTPS、CGI、環境変数、バックアップ／復元、アップデート、トラブルシューティング |
| [docs/user-guide.md](docs/user-guide.md) | 日報・月次締め・年報の運用、設定項目、指標の定義、傾向判定、PDF、CSV の書式 |
| [docs/development.md](docs/development.md) | ファイル構成、設計メモ、テストの実行方法 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 不具合報告・プルリクエストの手順 |
| [SECURITY.md](SECURITY.md) | 脆弱性の報告窓口 |
| [CHANGELOG.md](CHANGELOG.md) | 変更履歴 |

## ライセンス

Copyright (C) 2026 門王 (https://monou.jp/)

MedStat は **デュアルライセンス** で提供しています。

1. **GNU Affero General Public License v3.0 以降（AGPL-3.0-or-later）** — [LICENSE](LICENSE)
   どなたでも無償で利用・改変・再配布できます。改変したものをネットワーク越しに利用者へ提供する場合
   （院内 LAN のサーバーとして動かす場合を含む）は、その利用者に対応するソースコードを提供する必要があります（AGPL 第13条）。
   画面下部の「ソースコード」リンクの URL は環境変数 `MEDSTAT_SOURCE_URL` で変更できます。
2. **商用ライセンス（有償）** — AGPL の条件（ソースコードの開示など）に従わずに、改変版の組み込み・再配布・
   SaaS 提供などを行いたい場合のための独自ライセンスです。詳しくは [COMMERCIAL-LICENSE.md](COMMERCIAL-LICENSE.md) を参照してください。

同梱しているサードパーティ製ソフトウェア（Bootstrap、Chart.js）のライセンスは [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) を参照してください。

## 貢献

不具合報告・改善提案・プルリクエストを歓迎します。デュアルライセンスを維持するため、プルリクエストには
[コントリビューター・ライセンス契約（CLA）](CLA.md) への同意が必要です。手順は [CONTRIBUTING.md](CONTRIBUTING.md) を参照してください。

## 免責

本ソフトウェアは無保証です（[LICENSE](LICENSE) 第15条・第16条）。医療機関の公式な報告に利用する場合は、
各施設の責任において集計結果を確認してください。
