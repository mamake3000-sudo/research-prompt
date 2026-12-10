# DB統合 調査意思決定＆メタ指令書ビルダー（Research Prompt Hub v2.0.2）

Google Drive上の既存6大データベース（公庫・日銀・海外情報・国際経済・マクロ経済統計505系列・株式6手法監視ボード）＋補助結合3DB（公表カレンダー・統計ディクショナリ・全DB横断オントロジー）と、25公式RSS＋YouTube19チャンネルを裏付けエンジンとして活用し、**完全無料・API消費ゼロ（Google AI Pro 連携）**で「AI向けメタ指令書（種別A：調査テーマ選定指令書／種別B：6層調査プロンプト生成指示）」を生成する Streamlit Webアプリケーションです。

## v2.0.2 の主な特徴（v1.0.1 からの刷新点）

- **完全無料・API消費ゼロ構成**：`google-genai` 依存を完全撤廃。Streamlit 側は決定論的メタ指令書エンジンに特化し、生成したメタ指令書を Google AI Pro（Geminiチャット／Deep Research／NotebookLM）へコピー＆ペーストして壁打ち・調査を実行します。
- **2つの利用モード（テーマ未決定 × テーマ決定）**：
  - **種別A（テーマ未決定モード）**：4系統シグナル（統計異常・先回り・株式6手法・DB新着・広域トレンド・逆張りギャップ）の上位群を自動パックし、Web直近48時間トレンドと突合して「今日調べるべき5案」をAIに提案させる指令書をワンクリック出力。
  - **種別B（6層メタ指令書）**：複数シグナルのバスケット掛け合わせ、地域3階層、3層スコープ（Layer 1 コア根拠／Layer 2 広域クロス検証／Layer 3 対照・反証枠）、統計ディクショナリ解釈注意点、およびAI自己監査ゲートを凝縮出力（標準3,000〜6,000字／詳細フル展開切替＋トークン目安表示）。
- **S-1〜S-8・A-1〜A-4 全監査項目是正済**：
  - 全シート読込時にA列主キー空行（チェックボックス `FALSE` ゴミ行）を完全遮断。
  - 統計異常・逆張りギャップ・実在24冊 NotebookLM 正式名解決・Googleニュース一次報道再検索注釈に対応。
  - タブ3（生成履歴）から翌朝GASへ自動連動するパーソナル監視トリガー（`watch_series_ids` / `watch_keywords`）および前回基準日以降の定点観測差分メタ指令書生成に対応。

## v2.0.2 の追加改善点（v2.0.1 からの改修）

- **参照 NotebookLM の3冊キャップ撤廃＆全24冊自由選択**：タブ2で保有24冊（日銀6・公庫6・海外6・国際経済6）から上限なしで自由に選択・追加（隣接カテゴリー推奨NBのワンクリック追加含む）できるよう改修。
- **4冊以上時の自動分割精読リレー指示**：参照Notebookが4冊以上になった場合、1ターン最大3冊ずつのフェーズ割り当て（Phase 1〜N＋最終統合・レッドチーム反証）をメタ指令書へ自動挿入し、精読精度の低下・タイムアウトを防止。
- **タブ遷移エラー修正（`_pending_nav_tab` 遅延反映）**：タブ1からタブ2への転送ボタン押下時に発生していた `StreamlitWidgetAlreadyInstantiatedError` を、`app.py` 描画前の遅延状態反映へ変更して解消。

## ディレクトリ構成（全16ファイル）

```text
research-prompt-app/
├── app.py                        # エントリポイント（認証・シーン別プリセット4種・3タブ統括）
├── config.py                     # 定数・8シート物理カラム・3層上限・実在24冊Notebook解決マップ
├── services/
│   ├── __init__.py
│   ├── auth.py                   # SHA-256パスワードハッシュ認証 / Cloud Run IAP透過認証
│   ├── sheets_client.py          # ハブ8シート5分キャッシュ読込（S-1空行防御）＆非破壊書込
│   ├── db_router.py              # 3層スコープ振分・隣接カテゴリー連想・視点補正・差分抽出
│   └── meta_prompt_engine.py     # API消費ゼロ・種別A/B（6層メタ指令書）・日本語URL保護
├── ui/
│   ├── __init__.py
│   ├── sidebar.py                # 鮮度メトリクス・共通設定・テンプレート連動ガードレール
│   ├── tab_radar.py              # タブ1：広域シグナル・レーダー＆種別A＆バスケット選択
│   ├── tab_builder.py            # タブ2：3層スコープ＆地域3階層＆種別Bメタ指令書ビルダー
│   └── tab_history.py            # タブ3：生成履歴・定点観測差分＆翌朝監視トリガー管理
├── .streamlit/
│   └── secrets.toml.example      # Secrets設定テンプレート（APIキー不要）
├── requirements.txt              # streamlit / pandas / gspread / google-auth
├── .gitignore
└── README.md
```

## ローカル起動手順

1. 仮想環境を作成し、依存パッケージをインストールします。
   ```bash
   python -m venv .venv
   source .venv/bin/activate  # Windows: .venv\Scriptsctivate
   pip install -r requirements.txt
   ```
2. `.streamlit/secrets.toml.example` を `.streamlit/secrets.toml` へコピーし、以下を設定します。
   - `auth.password_sha256`（推奨：SHA-256ハッシュ）または `auth.password`
   - `google.hub_spreadsheet_id`：`Research_Prompt_Hub_DB` のスプレッドシートID
   - `gcp_service_account`：Google Cloud で発行したサービスアカウントJSON情報
3. **最小権限設定**：サービスアカウントの `client_email` に、`Research_Prompt_Hub_DB` **のみ**編集権限を付与します（既存の4大DBやマクロ統計DB・株式分析DBへは権限を付与しません）。
4. アプリを起動します。
   ```bash
   streamlit run app.py
   ```

## Streamlit Community Cloud デプロイ手順

1. GitHub のプライベートリポジトリへ `research-prompt-app/` 一式をプッシュします（`.streamlit/secrets.toml` は `.gitignore` 対象）。
2. Streamlit Community Cloud でリポジトリを選択し、Main file path に `app.py` を指定します。
3. App settings の **Secrets** 欄へ `.streamlit/secrets.toml` の内容を貼り付けてデプロイします。
