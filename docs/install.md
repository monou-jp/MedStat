# 導入・運用ガイド

- [1. 動作環境](#1-動作環境)
- [2. 担当者 PC で使う（ローカルモード）](#2-担当者-pc-で使うローカルモード)
- [3. 院内サーバーとして使う（サーバーモード）](#3-院内サーバーとして使うサーバーモード)
- [4. 常駐させる（Windows / Linux）](#4-常駐させるwindows--linux)
- [5. HTTPS で運用する（リバースプロキシ）](#5-https-で運用するリバースプロキシ)
- [6. Apache の CGI で動かす](#6-apache-の-cgi-で動かす)
- [7. 環境変数](#7-環境変数)
- [8. PDF の日本語フォント](#8-pdf-の日本語フォント)
- [9. バックアップと復元](#9-バックアップと復元)
- [10. アップデート](#10-アップデート)
- [11. セキュリティのチェックリスト](#11-セキュリティのチェックリスト)
- [12. トラブルシューティング](#12-トラブルシューティング)

## 1. 動作環境

| 項目 | 要件 |
|---|---|
| OS | Windows 10/11、Windows Server、macOS、Linux |
| Python | 3.10 以上 |
| ライブラリ | bottle, peewee, Jinja2, reportlab, waitress（`requirements.txt`。起動スクリプトが自動でインストール） |
| ブラウザ | Microsoft Edge / Google Chrome / Firefox / Safari の最新版 |
| ネットワーク | 不要（インストール時の `pip install` のみインターネットが必要） |

インターネットに接続できない PC に入れる場合は、接続できる PC で
`python -m pip download -r requirements.txt -d wheels` を実行して `wheels` フォルダーごと持ち込み、
`python -m pip install --no-index --find-links wheels -r requirements.txt` でインストールします
（持ち込む PC と同じ OS・Python バージョンで download してください）。

## 2. 担当者 PC で使う（ローカルモード）

ログインなしで、その PC からだけ使うモードです。他の PC からは接続できません。

**Windows**: `start_local.bat` をダブルクリックします。初回は `.venv` フォルダーを作ってライブラリを入れるため数分かかります。
ブラウザで `http://127.0.0.1:8765/` が開きます。終了はコマンド画面で `Ctrl+C`（または画面を閉じる）。

**macOS / Linux**: `./start_local.sh`

手動で行う場合:

```sh
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt     # macOS/Linux は .venv/bin/python
.venv/Scripts/python run.py local
```

最初に「設定」画面で病院名・病棟・診療科・病床数・カウントルールを登録します（[利用ガイド](user-guide.md#1-最初の設定)）。

## 3. 院内サーバーとして使う（サーバーモード）

ログインが必要になり、権限（管理者／入力担当／閲覧のみ）と操作ログが有効になります。

1. サーバーにする PC で `start_server.bat`（macOS/Linux は `./start_server.sh`）を実行します。
2. 初回はコマンド画面に **初期管理者のパスワード** が表示されます。ユーザー名 `admin` でログインし、
   右上のメニュー「パスワード変更」ですぐに変更してください。
   - パスワードを自分で決めたい場合は、起動前に環境変数 `MEDSTAT_ADMIN_PASSWORD` を設定します（ユーザーが1人もいないときだけ使われます）。
   - コマンドで作る場合: `python run.py adduser admin --role admin`
3. 「設定」→「ユーザー」で各担当者のアカウントを作成します。
4. Windows ファイアウォールで TCP 8080 の受信を許可します（管理者の PowerShell）:
   ```powershell
   New-NetFirewallRule -DisplayName "MedStat" -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow -Profile Domain,Private
   ```
5. 他の PC から `http://<サーバーのIPアドレス>:8080/` に接続します。

ポートや待ち受けアドレスの変更: `python run.py server --port 8090 --host 192.168.1.10`

### 権限

| 権限 | できること |
|---|---|
| 閲覧のみ | ダッシュボード・日報・月報・年報・分析の閲覧、PDF／CSV 出力 |
| 入力担当 | ＋日報入力、月次締め、月報修正、CSV 取込 |
| 管理者 | ＋確定公開・確定解除、年報確定、設定、ユーザー管理、バックアップ、操作ログ |

### ログインの保護

- パスワードは PBKDF2-SHA256（60万回）でハッシュ化して保存します。
- 同じユーザー名で 15 分以内に 10 回失敗すると、一時的にログインできなくなります。
- セッションは 12 時間有効です。パスワードを変更すると、他の端末のセッションは無効になります。
- 忘れた場合は、サーバー上で `python run.py adduser <ユーザー名> --role <権限>` を実行するとパスワードを再設定できます。

## 4. 常駐させる（Windows / Linux）

### Windows（タスク スケジューラ）

1. タスク スケジューラ →「タスクの作成」
2. 全般: 「ユーザーがログオンしているかどうかにかかわらず実行する」
3. トリガー: 「スタートアップ時」
4. 操作: プログラム `C:\MedStat\.venv\Scripts\python.exe`、引数 `run.py server`、開始 `C:\MedStat`

（[NSSM](https://nssm.cc/) などでサービス化しても構いません。）

### Linux（systemd）

```ini
# /etc/systemd/system/medstat.service
[Unit]
Description=MedStat
After=network.target

[Service]
User=medstat
WorkingDirectory=/opt/medstat
Environment=MEDSTAT_DB=/var/lib/medstat/medstat.db
ExecStart=/opt/medstat/.venv/bin/python run.py server --host 127.0.0.1 --port 8080
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

```sh
sudo systemctl enable --now medstat
sudo journalctl -u medstat     # 初期管理者パスワードの確認
```

## 5. HTTPS で運用する（リバースプロキシ）

MedStat 自体は HTTP で待ち受けます。HTTPS が必要な場合は nginx / IIS / Apache を前段に置き、MedStat は `127.0.0.1` だけで待ち受けます。

```nginx
server {
    listen 443 ssl;
    server_name medstat.example.lan;
    ssl_certificate     /etc/ssl/medstat.crt;
    ssl_certificate_key /etc/ssl/medstat.key;
    client_max_body_size 20m;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

```sh
MEDSTAT_SECURE_COOKIE=1 MEDSTAT_ALLOWED_HOSTS=medstat.example.lan \
  python run.py server --host 127.0.0.1 --trusted-proxy 127.0.0.1
```

> [!NOTE]
> MedStat はドメインのルート（`https://medstat.example.lan/`）に置く前提です。`/medstat/` のようなサブパスには対応していません。

## 6. Apache の CGI で動かす

常駐プロセスを置けない共用サーバー向けです。リクエストごとにプロセスが起動するため、サーバーモードより遅くなります。

1. ドキュメントルート（例: `https://medstat.example.lan/` に対応するディレクトリ）にリポジトリ一式を置きます。
2. `pip install -r requirements.txt` を、Apache が使う Python に対して実行します（または `index.cgi` の 1 行目をその Python に変更）。
3. `chmod 755 index.cgi`（改行コードは LF のままにしてください）
4. `mod_cgi` と `mod_rewrite` を有効にし、`AllowOverride All`（少なくとも `FileInfo Options AuthConfig Limit`）を許可します。
5. 同梱の `.htaccess` を編集し、データベースの場所と初期管理者パスワードを設定します。
   ```apache
   SetEnv MEDSTAT_DB /home/USER/medstat-data/medstat.db
   SetEnv MEDSTAT_ADMIN_PASSWORD 最初だけ使う十分に長いパスワード
   ```
   - データベースは **公開ディレクトリの外** に置くことを強く推奨します。Apache の実行ユーザーがそのディレクトリに書き込めるようにしてください（SQLite は同じディレクトリに `-wal` / `-shm` ファイルを作ります）。
   - 公開ディレクトリ内の `data/` を使う場合も、同梱の `.htaccess` で `.db` などのファイルへのアクセスを拒否しています（`mod_rewrite` 無効の環境ではアプリ自体が動きません）。`https://…/data/medstat.db` が **403/404 になること** を必ず確認してください。
6. ブラウザでアクセスし、admin でログインしてパスワードを変更したら、`MEDSTAT_ADMIN_PASSWORD` の行を削除します。

> [!CAUTION]
> `MEDSTAT_DEMO=1`（公開デモモード）は、毎日最初のアクセスで **すべてのデータを消してデモデータに置き換えます**。
> デモサイトを公開する目的以外では絶対に設定しないでください。

## 7. 環境変数

| 変数 | 既定値 | 内容 |
|---|---|---|
| `MEDSTAT_DB` | `<フォルダー>/data/medstat.db` | データベースファイルのパス（`run.py --db` が優先） |
| `MEDSTAT_ADMIN_PASSWORD` | なし | ユーザーが1人もいないときに作る管理者 `admin` のパスワード |
| `MEDSTAT_MODE` | `server` | CGI / WSGI 配置時のモード（`server` / `local`）。CGI では `server` のまま使ってください |
| `MEDSTAT_SECURE_COOKIE` | `0` | `1` で Cookie に Secure 属性を付ける（HTTPS 運用時） |
| `MEDSTAT_ALLOWED_HOSTS` | なし | 受け付ける Host ヘッダー（カンマ区切り）。未設定時、ローカルモードは `127.0.0.1` / `localhost` のみ、サーバーモードは制限なし |
| `MEDSTAT_FONT` | なし | PDF に埋め込む日本語フォント（.ttf/.ttc）のパス |
| `MEDSTAT_SOURCE_URL` | GitHub の URL | 画面下部「ソースコード」リンク先。改変版を運用する場合は改変版のソースの場所に変更（AGPL 第13条） |
| `MEDSTAT_DEMO` | `0` | `1` で公開デモモード（上記の注意を参照） |

## 8. PDF の日本語フォント

何も設定しなくても、次の順にフォントを探して埋め込みます。

1. `MEDSTAT_FONT` で指定したフォント
2. `medstat/fonts/` に置いた `.ttf` / `.ttc`（ファイル名に `Bold` を含むものは太字に使用）
3. Windows: BIZ UDPゴシック／メイリオ／游ゴシック／MS Pゴシック
4. Linux: IPAexゴシック・Takao など（例: `sudo apt install fonts-ipaexfont-gothic`）
5. 見つからなければ ReportLab 内蔵の平成角ゴシック（埋め込みなし。Acrobat Reader / Edge / Chrome で表示可）

フォントファイルはライセンス上の理由でリポジトリに含めていません（`medstat/fonts/` は Git の管理対象外）。

## 9. バックアップと復元

データはすべて 1 つのファイル（既定 `data/medstat.db`）に入っています。

| 方法 | 手順 |
|---|---|
| 画面から | 管理者で「CSV・バックアップ」→「データベースを丸ごとダウンロード（.db）」 |
| コマンド | `python run.py backup`（`backups/medstat_YYYYMMDD_HHMMSS.db`、既定で 30 世代） |
| 自動（Windows） | `backup.bat` をタスク スケジューラで毎日実行 |
| 自動（Linux） | cron: `0 2 * * * cd /opt/medstat && .venv/bin/python run.py backup --keep 60` |

稼働中でも安全にコピーできる方法（SQLite の `VACUUM INTO`）で作成します。エクスプローラーで `.db` を直接コピーする場合は、MedStat を停止してから行ってください。
バックアップは別のディスクや別の PC にも保存してください。

**復元**（MedStat を停止してから）:

```sh
python run.py restore backups/medstat_20261201_020000.db
```

現在のデータは `data/medstat.before_restore_日時.db` に退避されてから置き換わります。

## 10. アップデート

1. MedStat を停止し、[バックアップ](#9-バックアップと復元)を取ります。
2. 新しい版のファイルで上書きします（`git pull`、または ZIP を展開して `data/` `backups/` `.venv/` `medstat/fonts/` 以外を置き換え）。
3. `python -m pip install -r requirements.txt` でライブラリを更新します。
4. 起動します。データベースの項目追加は起動時に自動で行われます。

[CHANGELOG.md](../CHANGELOG.md) で変更点を確認してください。

## 11. セキュリティのチェックリスト

- [ ] インターネットから直接アクセスできる場所に置いていない（院内 LAN／VPN のみ）
- [ ] 初期管理者のパスワードを変更した。`MEDSTAT_ADMIN_PASSWORD` を設定したままにしていない
- [ ] 「設定」→「基本設定」の「ログインを必須にする」が有効になっている
- [ ] 担当者ごとにアカウントを分け、必要最小限の権限にしている
- [ ] HTTPS で運用する場合は `MEDSTAT_SECURE_COOKIE=1`
- [ ] CGI の場合、`/data/medstat.db` などが Web から取得できないことを確認した
- [ ] バックアップを定期的に取り、別の場所に保管している。バックアップファイル（ユーザー情報を含む）の保管場所のアクセス権を制限している
- [ ] ローカルモードは担当者 PC だけで使っている（他の PC に公開しようとしない）

## 12. トラブルシューティング

| 症状 | 対処 |
|---|---|
| `start_local.bat` がすぐ閉じる | Python がインストールされていない／PATH にない。`py -3 --version` を確認 |
| 他の PC から接続できない | サーバーモードで起動しているか、ファイアウォールで 8080 を許可したか、IP アドレスが正しいか |
| 「Host ヘッダーが許可されていません」 | ローカルモードに `127.0.0.1` 以外の名前で接続している。共有するならサーバーモードを使う。リバースプロキシ配下なら `MEDSTAT_ALLOWED_HOSTS` を設定 |
| 「CSRFトークンが不正です」 | 画面を長時間開いたままにした・Cookie を消した。再読み込みしてやり直す |
| ログインできない（ロック） | 15 分待つ。管理者は `run.py adduser` でパスワードを再設定できる |
| PDF の文字が □ になる | [8. PDF の日本語フォント](#8-pdf-の日本語フォント) を参照 |
| `database is locked` | 同じ `.db` を複数のサーバーで共有していないか確認（ネットワークドライブ上の SQLite は非推奨） |
