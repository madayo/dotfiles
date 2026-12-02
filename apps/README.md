# ローカルアプリ

Docker Compose が `apps/` から共通の Python イメージをビルドします。ブラウザでは同じポートを使い、URL の最初のディレクトリでアプリを切り替えます。

| URL | 画面 |
| --- | --- |
| [http://127.0.0.1:42673/](http://127.0.0.1:42673/) | アプリ一覧 |
| [http://127.0.0.1:42673/session-dashboard/](http://127.0.0.1:42673/session-dashboard/) | Claude Code・Codex のセッションダッシュボード |

起動・停止や設定、操作方法は各アプリの README を参照してください。 [セッションダッシュボード](session-dashboard/README.md)

## 共通構成

```text
apps/
├── Dockerfile             共通イメージ
├── compose.yaml           公開ポートとホストのマウント
├── requirements.txt       イメージの Python 依存関係
├── server.py              アプリの検出、URL の振り分け、アプリ一覧
├── index.css              アプリ一覧のスタイル
└── session-dashboard/     アプリ本体と README
```

## アプリを追加する

1. `apps/my-tool/web/index.html` を作ります。ディレクトリ名は半角英小文字・数字・区切りのハイフンを使います。`health` は起動確認用の予約名です。
2. CSS、JavaScript、画像は同じ `web/` の下に置き、`app.css` や `./assets/icon.png` のように相対 URL で参照します。
3. `bin/ai/session-dashboard.sh up` で再ビルドします。アプリ一覧に `my-tool` が現れ、`http://127.0.0.1:42673/my-tool/` で開けます。

API が必要な場合は、同じアプリディレクトリの `app.py` に `Application` クラスを置きます。任意の `title` をアプリ一覧に表示します。`get(self, request, path, query)` と `post(self, request, path)` で、そのアプリの `/api/` 以下を処理できます。たとえば `/my-tool/api/ping?x=1` は `path="/api/ping"`、`query="x=1"` として届きます。応答には `request.respond(200, {"ok": True})`、該当しないルートには `request.not_found()` を使います。画面側は `fetch("api/ping")` のように相対 URL で呼びます。依存関係が増えたら `apps/requirements.txt` に追加します。

`apps/` は Docker のビルド対象です。アプリの実行時データや認証情報は外に置き、必要な場合にだけ `apps/compose.yaml` でマウントします。各アプリは同じコンテナで動きます。
