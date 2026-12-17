# サードパーティ製ソフトウェア

## 同梱しているもの（`medstat/static/vendor/`）

| ソフトウェア | バージョン | ライセンス | 著作権表示 |
|---|---|---|---|
| [Bootstrap](https://getbootstrap.com/) | 5.3.8 | MIT | Copyright (c) 2011-2025 The Bootstrap Authors |
| [Chart.js](https://www.chartjs.org/) | 4.5.1 | MIT | Copyright (c) 2025 Chart.js Contributors（ファイル先頭の表記による） |

### MIT License

```
Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## インストール時に取得するもの（`requirements.txt`。同梱はしていません）

| ソフトウェア | ライセンス |
|---|---|
| [Bottle](https://bottlepy.org/) | MIT |
| [peewee](https://github.com/coleifer/peewee) | MIT |
| [Jinja2](https://palletsprojects.com/p/jinja/) / MarkupSafe | BSD-3-Clause |
| [ReportLab](https://www.reportlab.com/opensource/) | BSD-3-Clause |
| [waitress](https://github.com/Pylons/waitress) | ZPL-2.1 |

## フォント

PDF の日本語フォントは同梱していません。利用者の環境にあるフォント（Windows の BIZ UDPゴシック等）または
利用者が `medstat/fonts/` に置いたフォントを、それぞれのライセンスに従って PDF に埋め込みます。
