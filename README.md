# 🧭 Research Prompt Hub `v2.2.0`

保有6大データベース（公庫・日銀・海外情報・国際経済・マクロ経済統計505系列・株式6手法）× 公式RSS/Atom × YouTube19ch × 統計異常5類型を統合し、**Google AI Pro（Geminiチャット / Deep Research / NotebookLM）へそのまま貼り付けられる高品質メタ指令書**を生成する、完全無料・API消費ゼロの Streamlit Web アプリです。

## ✨ v2.2.0 の主なアップデート（レポート＆最終プロンプト資産庫・4タブ構成）

- **4タブ構成へ拡張**：タブ4 `📚 レポート＆最終プロンプト資産庫`（`08_Report_Asset_Ledger`・全23列連携）を新設。
  1. **🔎 ① 検索・閲覧＆改版履歴**：2階層カテゴリーピル・地域/視点/深度/ステータス（既定 `ACTIVE`）・横断検索、最終プロンプト全文コピー＆`.md`保存、同一 `series_key` の改版履歴タイムライン、ステータス変更・URL/タグ追記。
  2. **🔄 ② 最新データでリバイス＆差分比較**：前回基準日以降の新着資料・統計へ `🆕前回以降の新着` / `📌前回使用済` バッジを付与し、`st.data_editor` で差し替え選択 → 5層統合指令書（前回骨格継承＋最新データパック＋4列差分比較表出力ルール＋末尾JSONルール）を生成、およびタブ2ビルダーへの条件フル引き継ぎに対応。
  3. **📥 ③ 1ペースト登録＆Google Docs自動保存**：種別Bメタ指令書末尾へ標準付与される `// === RESEARCH_PROMPT_HUB_ASSET_V1 ===` JSONブロックを1ペーストで自動抽出・正規化。既存 `series_key` 一致時は自動で `Rev+1` & `parent_report_id` を提案し、保存時に旧 `ACTIVE` 版を自動 `SUPERSEDED` 化。
- **Google Docs 自動生成（経路B）＆手動URLフォールバック（経路A）**：`.streamlit/secrets.toml` に任意の `[publisher]`（`gas_webapp_url`, `token`, `folder_id`）を設定すると Python標準 `urllib.request` のみで GAS Web App 経由の Google Doc 自動生成が可能（`requirements.txt` 追加依存ゼロ）。未設定・エラー時は経路A（URL手動指定で台帳保存）へ安全にフォールバック。
- **タブ3 履歴との相互連携**：`05_Generation_History` の各履歴に紐づく `08_Report_Asset_Ledger` 登録済みレポート件数・最新Docリンクを補足表示。

## ✨ v2.1.0 の主なアップデート（全面監査是正＋UI/UX刷新）

### セキュリティ・不具合修正（Wave 1）
- **S-1 認証強化**：Cloud Run IAP 透過認証ヘッダー（`X-Goog-Authenticated-User-Email`）をオプトイン化（`[auth].trust_iap_header = true` 明示時のみ有効。Streamlit Community Cloud 等の Public 運用時は既定 `false` でヘッダー偽装を遮断）。
- **S-2 手動追加検索の安定化**：Layer 1 手動追加検索を独立確定リスト方式へ分離し、検索語変更時の `StreamlitAPIException` クラッシュを解消（複数検索語からの積み上げ追加・個別削除に対応）。
- **S-3 バスケット選択の即時同期**：タブ1のチェックボックスに `on_change` コールバックを導入し、1件目選択直後から上部の「タブ2へ送る」ボタンと件数が即座に反映。
- **S-4 3層スコープ選択の0件解除＆コンテキスト連動**：不要な層の0件解除を保持しつつ、カテゴリー／バスケット／Notebook切替時のみ推奨資料へ自動同期。
- **S-5 定点観測差分メタ指令書の完全復元**：タブ3の差分生成で `region_path`（地域3階層）・`watch_series_ids`（監視統計系列）・`watch_keywords`・対照系列・解釈注意点を自動復元・注入。タブ2ビルダーへの引継ボタンおよび直接履歴保存ボタンを追加。
- **S-6 稼働ヘルス可視化**：サイドバーの鮮度パネルに `00_DB_Registry` の持ち越し・エラー（`WARN`/`ERROR`）および `07_External_Sources` の取得異常（HTTP 403等）を警告表示。
- **A-1 / A-3 / A-4 / A-6**：都市名からの地域3階層復元で具体地区行を優先（例：「浜松」→「中部/静岡県/西部（遠州）」）、タブ遷移時の旧生成結果残留クリア、地域ブースト接続、全系統初期表示、動的キャプション集計に対応。

### UI/UX 刷新（Wave 2）
- **階層選択の直感化**：
  - **カテゴリー2階層**：大分類6領域 → 中分類 → 切り口を横並びピルボタンで1クリック切替。
  - **地域3階層**：頻出地域（全国／静岡県・西部（遠州）／静岡県・全県／中部・東海圏）を1クリック選択＋その他地域のみ3段カスケード展開。
  - **NotebookLM 24冊**：4系統（🏛️日銀6・🏦公庫6・🌐海外6・📊国際経済6）の階層マトリクス＋`⭐推奨`バッジ＋系統一括ON/OFF＋4冊以上時のリレー構成リアルタイムプレビュー。
- **タブ1 視認性向上**：クイック絞り込みピル（重要65点+／逆張りギャップ／個人監視一致／統計・先回り／株式6手法／DB新着）＋大分類ピル＋スコア帯カラーバッジ（🔴80+ / 🟠65+ / 🔵50+）。
- **タブ2 資料テーブル選択**：3層スコープとマクロ統計を `st.data_editor` のチェックボックス付き一覧表へ刷新し、タイトル全文・ティア・公表日・適合スコアを見ながらON/OFF可能。
- **タブ3 定点観測俯瞰ボード**：9トラックを含む定点観測ポートフォリオの期限・監視・レポート有無を一覧表で俯瞰表示。

## 🚀 セットアップ・起動手順

```bash
pip install -r requirements.txt
cp .streamlit/secrets.toml.example .streamlit/secrets.toml
# .streamlit/secrets.toml に hub_spreadsheet_id / gcp_service_account / auth.password_sha256 を設定
streamlit run app.py
```

### パスワードハッシュ（`password_sha256`）の生成方法

```bash
python -c "import getpass, hashlib; pw=getpass.getpass(); print(hashlib.sha256(pw.encode('utf-8')).hexdigest())"
```

## 📁 ファイル構成（全20ファイル）

- `app.py` — エントリポイント・シーン別プリセット・画面遷移
- `config.py` — 全9シート定義（`08_Report_Asset_Ledger` 23列含む）・NotebookLM 24冊4系統マスタ・クイック地域プリセット
- `services/auth.py` — SHA-256認証・オプトイン式 IAP 透過認証
- `services/sheets_client.py` — ハブスプレッドシート読込・非破壊書込・稼働ヘルスメトリクス
- `services/db_router.py` — 3層スコープ自動ルーティング・地域復元・定点差分抽出
- `services/meta_prompt_engine.py` — 種別A／種別B 6層メタ指令書・新着差分抽出・5層リバイス指令書エンジン
- `services/asset_parser.py` — `RESEARCH_PROMPT_HUB_ASSET_V1` 資産メタJSON抽出・正規化パーサー
- `services/doc_publisher.py` — 経路B（GAS Web App経由Google Docs自動生成・標準ライブラリのみ）
- `ui/widgets.py` — 互換ピル選択ヘルパー・スコア帯カラーバッジ
- `ui/sidebar.py` — 鮮度＆稼働ヘルス・共通設定・テンプレート連動ガードレール
- `ui/tab_radar.py` — タブ1：広域シグナル・レーダー＆テーマ選定
- `ui/tab_builder.py` — タブ2：3層スコープ＆メタ指令書ビルダー
- `ui/tab_history.py` — タブ3：生成履歴・定点観測ポートフォリオ＆差分生成
- `ui/tab_assets.py` — タブ4：レポート＆最終プロンプト資産庫（検索・改版履歴／リバイス＆差分比較／1ペースト登録）
