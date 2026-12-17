# 開発者向けメモ

## ファイル構成

```
run.py                   起動・コマンドライン（local / server / pdf / import / backup / restore ...）
index.cgi                Apache CGI 用エントリポイント（設定は環境変数）
start_*.bat / start_*.sh 起動スクリプト（初回に .venv を作成）
backup.bat               バックアップ（タスク スケジューラ用）
.htaccess                CGI 配置時の Apache 設定（データ・ソースへのアクセス拒否を含む）
medstat/
  __init__.py            バージョン
  config.py              環境変数による設定、CGI/WSGI 用の初期化、公開デモモード
  models.py              データモデル（SQLite / Peewee）、設定の既定値、マイグレーション
  calc.py                集計（日報層／月報層の採用判定、月報・年報・指標定義）
  rules.py               カウントルール（新生児・死亡・同日入退院・外来計）
  daily.py               日報（繰越・在院数自動計算・未入力日・日報データ・入力チェック）
  monthclose.py          月次締め・確定公開・年報確定
  analysis.py            傾向分析・着地予測・月次の入力チェック
  pdfreport.py           PDF（ReportLab、グラフは自前描画）
  csvio.py               CSV 入出力（UTF-8 / Shift_JIS）
  auth.py                パスワードハッシュ、セッション、ログイン制限
  web.py                 画面（Bottle + Jinja2）、権限・CSRF・セキュリティヘッダー
  demo.py                デモデータ（架空の病院）
  util.py                年月・年度・祝日などのユーティリティ
  templates/             画面テンプレート
  static/                CSS / JS（Bootstrap・Chart.js 同梱）
  fonts/                 PDF 用フォントの置き場所（Git 管理外）
samples/                 CSV 書式見本
tests/                   pytest
docs/                    ドキュメント
data/                    データベース（Git 管理外）
```

## 設計メモ

- **2 層のデータ**: 日報層（`Daily*`）と月報層（`InpatientRecord` など）。どちらを月報・年報に使うかは
  「修正運用モード」と月のステータス（open / draft / published）で決まります（`calc.Store._use_monthly`）。
- **カウントルールは集計時に適用**: 入力値はそのまま保存し、`rules.Rules` が集計のたびに解釈します。設定変更で過去分も再計算されます。
- **在院数の自動計算**: `daily.recalc_census_forward` が保存日以降を連続して再計算します（締め済み・確定済みの日で停止）。
- **外部ライブラリなしの統計**: `analysis.py` は t 分布の p 値（不完全ベータ関数）まで標準ライブラリだけで計算しています。
- **オフライン動作**: CDN を使いません。

## テスト

```sh
python -m pip install -r requirements-dev.txt
python -m pytest
```

`tests/conftest.py` が一時 DB にデモデータを作り、WSGI を直接呼び出して画面・PDF・権限を確認します。
GitHub Actions（`.github/workflows/ci.yml`）で Windows / Linux、Python 3.10〜3.13 のテストを実行します。

## リリース手順

1. `medstat/__init__.py` の `__version__` と `CHANGELOG.md` を更新
2. `python -m pytest`
3. タグ `vX.Y.Z` を付けて push し、GitHub の Releases を作成
