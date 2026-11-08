# Windows asyncio 接続終了時の互換処理

## 問題と修正範囲

Windows の CPython 3.14 Proactor では、クライアントが FIN を送り、その後に
未読応答を残して接続を閉じると、終了コールバック内の
`socket.shutdown(SHUT_RDWR)` が `ConnectionResetError: [WinError 10054]` を
送出する場合がある。例外は後続のソケット閉鎖、サーバーからの切り離し、完了フラグ
設定を中断する。200 アクセスログはクライアントの受信完了を保証しない。

数式を読み込まない `/static/login.js` と asyncio だけの実 TCP サーバーで再現した。
数式導入による発生頻度の変化や、利用者が提示した各接続の FIN/RST 順序は未確定。
ログインへの 303 と認証 Cookie の状態は別問題として扱う。

上流修正:

- [CPython gh-160429](https://github.com/python/cpython/issues/160429)
- [本体修正 GH-160909](https://github.com/python/cpython/pull/160909)
- [3.14 バックポート GH-161392](https://github.com/python/cpython/pull/161392)

`src/ollama_web/windows_asyncio.py` は上流と同じ範囲、すなわち **shutdown 呼び出しだけの
ConnectionError** を捕捉する。コールバック全体の抑制・再実行は行わない。
プロトコルの例外は後始末後に伝播し、shutdown の一般 OSError や close/detach の
例外も隠さない。標準ライブラリのファイル、ループ方針、認証、CSP/CORS、数式 UI は
変更しない。Selector への切り替えも行わず、MCP stdio の subprocess を維持する。

## 適用条件と運用

ASGI lifespan の起動時、HTTP 接続受付前に実行する。通常の `ollama-web` と
`uvicorn ollama_web.app:app` の双方をカバーする。`--lifespan off` は対象外。

以下をすべて満たす場合だけ適用する。

1. Windows の CPython 3.14。
2. 実行中のループが BaseProactorEventLoop。
3. 対象メソッドの出自と、ソース AST の SHA-256 が照合済みの未修正実装に一致。

ソース AST の比較はコメント・書式の違いを許容するが、実行内容の変更は許容しない。
修正済み上流実装は認識して適用を省略する。未知の実装・ソースを取得できない環境は
上書きせず WARNING を記録する。バージョン番号だけで未修正とは判定しない。
二重適用は行わない。起動後の適用はプロセス内の Proactor transport 全体に及ぶ。
終了待ちの transport や同居するアプリを保護するため、lifespan 終了時に元へ戻さない。
アプリの再起動でプロセス内の変更は解消される。

`<data_dir>/server.log` の確認対象:

| メッセージ | 意味 |
|---|---|
| `Installed Windows Proactor shutdown cleanup guard (CPython gh-160429)` | 対象の未修正版へ適用した |
| `Windows Proactor cleanup is already fixed upstream; guard not needed` | 修正済み上流実装なので適用不要 |
| `Windows Proactor cleanup guard not applied: unrecognized runtime implementation` | 未知の実装のため未適用。対象エラーの解消は保証しない |

非 Windows、CPython 3.15 など対象外の環境では適用せず、この互換処理のログも出さない。
非公開 API への暫定依存なので、Python 更新時には対象テストを実行する。
サポートする Windows ランタイムが公式修正を含む版へ移行できたら、互換モジュールと
lifespan の呼び出しを撤去する。ソースが変わった際に照合値を無条件で追加しない。

## 検証方法

通常のブラウザ操作では通信タイミングを固定できないため、再現しないことだけを
合格根拠にしない。主な保証は障害注入テストで終了状態を直接検査することとする。

```powershell
.venv/Scripts/python.exe -m pytest tests/test_windows_asyncio.py tests/test_windows_asyncio_app.py -q -p no:cacheprovider
.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider
.venv/Scripts/python.exe -m ruff check src/ollama_web/windows_asyncio.py src/ollama_web/app.py tests/test_windows_asyncio.py tests/test_windows_asyncio_app.py scripts/check_wheel_install.py
.venv/Scripts/python.exe -m mypy src/ollama_web/windows_asyncio.py
```

| ゲート | 判定 | 合格条件 | 検証 |
|---|---|---|---|
| G0 原因 | 合格 | 提示スタックと後始末中断の再現 | 修正前の隔離実験で asyncio 単体・実アプリ各 10/10 再現 |
| G1 異常終了 | 合格 | shutdown の ConnectionError 後にも close、参照解除、detach、完了設定が済む | 障害注入。サーバー有無、reset/abort/broken pipe を確認 |
| G2 正常終了 | 合格 | 正常な後始末を維持し、通知・閉鎖は 1 回 | 正常系と重複コールバック、閉鎖済みソケット、pipe の試験 |
| G3 例外の限定 | 合格 | 対象外例外を隠さない | protocol、shutdown の一般 OSError、close、detach の失敗注入 |
| G4 適用条件 | 合格 | 対象だけに適用し、未知・修正済み・重複・対象外を安全に扱う | 条件別単体試験と実 Windows ソースの照合 |
| G5 実 TCP | 合格 | FIN 後 RST の接続終了を完了し、後続通信が成功 | Windows Proactor 10 接続の全終了状態、実 ASGI 10 接続と後続 HTTP を検査 |
| G6 回帰 | 合格（実モデルは未確認） | 起動・認証・チャット・停止・MCP・数式等の維持 | 既存テスト全体、Chromium の途中終了/読み込み完了後終了 20 タブ |
| G7 記録 | 合格 | 適用条件と撤去条件を追跡できる | 本文書、起動ログ、PSF 帰属・同梱ライセンス |

Windows 実 TCP 試験は、EOF を確認してからクライアントを閉じるテスト専用の同期を使う。
本番の処理に待機や再試行は追加しない。非 Windows で Windows 実 TCP 試験が skip
されても、Windows ゲート合格とは扱わない。Chromium でのタブ終了は補助検証であり、
利用者端末やすべての通信切断パターンを網羅する保証ではない。

## 実施結果（2026-11-08）

Windows 11、CPython 3.14.3、Uvicorn 0.49.0 で実施。
追加テスト 27 件が成功。Windows 実 TCP 10 接続の後始末完了、実 ASGI 10 接続後の
継続応答、Chromium 20 タブ終了時のコールバック例外 0 件を確認した。

| 実行 | 結果 |
|---|---|
| 追加テスト 2 ファイル | 27 passed、7.46 秒 |
| 全体回帰 | 386 passed / 3 skipped、213.71 秒。既存の実モデル試験 2 件と、適用後の元メソッド照合 1 件が skip |
| 元メソッド照合の修正後 | テスト収集時に元メソッドを保持し、先行する lifespan に影響されず照合するよう改善。単体 25 件すべて成功 |
| wheel インストール先で非 UI 回帰 | 349 passed / 40 deselected / skip なし、54.45 秒。上記の照合試験も成功。`pythonpath=` で src を外し、インストール先を確認して実行 |
| Chromium | 全体回帰内の UI 試験 38 件成功。実モデルを必要とする既存 UI 試験 2 件は skip。今回のタブ終了試験では 20 タブでコールバック例外 0 件 |
| 静的検査 | `ruff check src tests scripts/check_wheel_install.py`、互換モジュールの mypy が成功 |
| 配布 | wheel/sdist ビルドと同梱検査が成功。別ディレクトリへ wheel を依存追加なしでインストールし、起動時適用、login.js の 200、CSP ヘッダー、認証状態 API、PSF ライセンス同梱を確認 |

テスト依存は既存のロック済み環境を使用した。新しい Python 依存の追加や uv.lock の
変更はない。Starlette/AnyIO の既存の非推奨警告 1 件は今回の修正対象外。
成果物は `.cache/proactor-targeted/`、`.cache/proactor-full/`、
`.cache/proactor-wheel-tests/`、`dist/proactor-validation/` に保存した。

非 Windows、CPython 3.15、修正済み・未知の実装への適用判定は、条件を模擬した
単体試験で確認する。これらの OS／Python 実機を追加実行したという意味ではない。

## 手元での確認

1. 既存サーバーを終了し、普段の起動コマンドで起動し直す。
2. 対象環境では `<data_dir>/server.log` の適用ログを確認する。
   未知の実装の WARNING があれば、今回の互換処理は適用されていない。
3. ログイン、再読み込み、タブ終了、チャット送信・停止を行い、継続利用できることを確認する。
4. 対象の traceback が再発する場合は Python の正確な版、起動コマンド、適用ログ、
   traceback を記録し、別のコールバックや別の例外かを区別する。

利用者の LAN 端末での修正後確認は未実施。通常操作で再現しないことは、障害注入と
Windows 実 TCP の検証を置き換えるものではない。
