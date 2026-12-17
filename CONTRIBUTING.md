# MedStat への貢献

不具合報告・改善提案・ドキュメントの修正・プルリクエストを歓迎します。

## はじめに: コントリビューター・ライセンス契約（CLA）

MedStat は **AGPL-3.0-or-later と有償の商用ライセンスのデュアルライセンス** で提供しています。
貢献を両方のライセンスで提供できるようにするため、**プルリクエストには [CLA.md](CLA.md) への同意が必要です**。

- プルリクエストの説明欄（テンプレート）にある CLA のチェックボックスにチェックを入れてください。
- チェックが入っていないプルリクエストは、自動チェック（`CLA` ワークフロー）が失敗し、取り込まれません。
- 勤務先の業務として作成したコードを送る場合は、事前に勤務先の許可を得てください（CLA 第5条）。
- 他のプロジェクトのコードを含める場合は、出典とライセンスを明記してください。GPL 系のみで提供されているコードなど、商用ライセンスで再頒布できないものは受け付けられません。

Issue での報告や提案だけであれば、CLA への同意は不要です。

## 不具合の報告

[Issues](https://github.com/monou-jp/MedStat/issues) から「不具合報告」テンプレートで登録してください。

- **実在の病院の統計データ・患者に関する情報は絶対に貼り付けないでください。** 再現データが必要な場合はデモデータ（`python run.py demo`）で再現するか、数値を架空のものに置き換えてください。
- セキュリティ上の問題は Issue に書かず、[SECURITY.md](SECURITY.md) の方法で報告してください。

## 開発環境

```sh
git clone https://github.com/monou-jp/MedStat.git
cd MedStat
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements-dev.txt     # macOS/Linux は .venv/bin/python
.venv/Scripts/python run.py demo --yes
.venv/Scripts/python run.py local
```

テストの実行:

```sh
python -m pytest
```

ファイル構成と設計メモは [docs/development.md](docs/development.md) を参照してください。

## プルリクエストの手順

1. 大きな変更の場合は、先に Issue で方針を相談してください。
2. `main` から作業用のブランチを作成します。
3. 変更を加え、必要に応じてテスト（`tests/`）とドキュメント（`README.md`、`docs/`、画面の「使い方」）を更新します。
4. `python -m pytest` がすべて成功することを確認します。
5. プルリクエストを作成し、テンプレートに沿って説明を書き、**CLA のチェックボックスにチェック**を入れます。

## コーディングの方針

- Python 3.10 以上で動くこと。実行時の依存ライブラリは増やさない方針です（追加が必要な場合は Issue で相談してください）。
- 画面はインターネット接続なしで動くこと（CDN を使わず、ライブラリは `medstat/static/vendor/` に同梱。ライセンスは `THIRD_PARTY_NOTICES.md` に追記）。
- 新しいファイルの先頭には次のライセンス表記を入れてください。
  ```python
  # SPDX-License-Identifier: AGPL-3.0-or-later
  ```
- 画面の文言・ドキュメントは日本語で書きます。
- 集計ロジック（`calc.py` `rules.py` `daily.py`）を変更する場合は、どの病院のどのような運用で必要かを説明し、既存のカウントルール設定の結果が変わらないことをテストで確認してください。
- テンプレートでは、利用者が入力した値（病棟名など）を `onclick` などの JavaScript の中に直接埋め込まないでください（`data-*` 属性を使う）。
