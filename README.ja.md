<div align="center">

# multi-ai-collab-kit

**マルチ AI ワークフローのための統一ガバナンス・階層ルール同期・クロスプラットフォーム連携ツールキット**

[![Version](https://img.shields.io/badge/version-1.2.0-blue.svg)](VERSION)
[![Status](https://img.shields.io/badge/状態-アーカイブ済-lightgrey.svg)](#プロジェクト状態アーカイブ済)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)](pyproject.toml)
[![Node.js](https://img.shields.io/badge/node.js-20%2B%20(任意)-339933.svg)](tools/local_mcp_bridge/README.md)
[![Dependencies](https://img.shields.io/badge/コア依存-ゼロ-brightgreen.svg)](pyproject.toml)

[English](README.md) | [简体中文](README.zh-CN.md) | **日本語**

</div>

---

## プロジェクト状態（アーカイブ済）

> **本リポジトリは `v1.2.0`（2026-12-16）をもって正式にアーカイブし、今後の機能更新・保守は終了します。**
>
> 階層ルール同期（MAR）、`ORIGIN` 信頼境界、ローカル選択カード、クラウド Web AI 向けブラウザブリッジ ＆ Super-MCP までを一から組み上げた経験は非常に貴重なものでした。現在では **CodexHost** の導入と主力モデルの絞り込み（Antigravity / Web 版 Gemini / CodexHost 上の GPT）により、独自の多プラットフォーム連携層を維持し続ける必要性が薄れたため、現行の CodexHost 構成（`host-only` ルート ＆ カードサービス v6）へ合わせた最終脱敏版 `v1.2.0` をもって封存します。コードとドキュメントは MIT ライセンスのもと引き続き参照・フォーク可能です。

---

## 概要

`multi-ai-collab-kit` は、デスクトップアプリ・エディタ・Web ブラウザ上で動作する複数の AI アシスタントを、一貫したルールと安全な配送制御の下で連携させるローカルファーストのツールキットです。本リポジトリでは 2 つの柱を統合しています。

1. **Hub ガバナンス ＆ MAR 階層ルール同期エンジン** — 旧独立リポジトリ [`multi-ai-rules`](https://github.com/nisekoe/multi-ai-rules) を完全統合・拡張。毎ターン読み込むコアルールを簡潔に保ち、手順書はオンデマンドのシナリオパックへ分離。バージョンハンドシェイクとスナップショット付きロールバック可能な相互編集を提供します。
2. **異種デスクトップウィンドウ ＆ クラウド Web AI リアルタイム連携** — すでに開いている複数 AI セッション間で、誤送信を防ぎながらタスクや結論を受け渡します。ローカルのウィンドウ選択カード、`ORIGIN` 信頼境界、4 状態のエビデンス付き受領記録、さらに Web AI 向けブラウザブリッジ拡張とローカル Super-MCP を備えています。

---

## 解決する課題

複数の AI プラットフォームを並行運用すると、次の 4 つの問題が発生しがちです。

- **プロンプト肥大化とルール乖離**：すべてのルールを各クライアントへ手作業でコピーすると、コンテキスト消費と版ズレが止まりません。
- **ウィンドウ誤送信**：複数プロジェクトを同時に開いた状態では、アーカイブ済みや保護対象ウィンドウへの誤投函が起こりやすくなります。
- **AI 間権限の混同**：発信元の境界がないと、別 AI からの依頼が人間の承認と誤認され、削除や外部公開などの不可逆操作につながるリスクがあります。
- **Web 版 AI の孤立**：ブラウザ上の AI はローカルファイルやデスクトップ側 AI と連携しにくく、画面認識やクリップボード奪取に頼る方式は不安定です。

---

## アーキテクチャ概要

```mermaid
flowchart TB
    User["人間オーナー（不可逆操作の最終承認者）"]
    Hub["共有 Hub（MAR コアルール + オンデマンドパック + ロールカード）"]
    Facade["統一ルーター（tools/collab_send.py + ORIGIN ヘッダ）"]
    Gate["配送ゲート ＆ 選択カード（card_service.py + receipt_tri.py）"]

    User --> Hub
    User --> Gate
    Hub --> Facade
    Facade --> Gate

    Gate --> DSH["DSH デスクトップ（Harbor プラグイン）"]
    Gate --> AG["Antigravity（ローカル LS 直接接続）"]
    Gate --> Codex["CodexHost（ローカル RPC：auto / steer / queue）"]
    Gate --> WebAI["Web 版 Gemini（ブラウザブリッジ + ローカル Super-MCP）"]
```

---

## 主な機能

1. **Hub 一括初期化 ＆ MAR 階層ルール同期**（`init_hub.py`、`tools/mar.py`、`tools/mar_core.py`）
   - コアルールとシナリオパック（配送・完了・検索）を分離し、`mar bump` で差分発行、`mar check` で版ズレ検知と自動補正を実施。
   - `<!-- PROTECTED:BEGIN --> ... <!-- PROTECTED:END -->` により各ロールの人格・識別領域を保護し、`mar patch` / `mar rollback` で安全に相互改善できます。
2. **新プラットフォーム標準 7 ステップ導入**（`tools/onboard_platform.py`）
   - 独立ワークスペース、ロールカード、`hosts.json` 登録、初回ハンドシェイク確認表を 1 コマンドで生成します。
3. **薄い統一ファサード ＆ 独立アダプタ設計**（`tools/collab_send.py`）
   - 必要なプラットフォームだけを選択導入でき、各アダプタの終了コードと証跡をそのまま保持します。
4. **クラウド Web AI リアルタイムブリッジ**（`tools/local_mcp_bridge/`、`extensions/web-ai-bridge/`）
   - 依存ゼロの Node.js ローカル Super-MCP（OAuth 2.1 PKCE + Cloudflare Tunnel / Worker 対応）と MV3 ブラウザ拡張により、OCR やクリップボード操作なしで双方向連携します。ツール実行の承認は常に人間が行います。
5. **ORIGIN 信頼境界・視覚選択カード・4 状態受領記録**
   - すべての AI 間メッセージ先頭に `[ORIGIN peer_agent=... | trust=peer_only | no_irreversible_approval]` を付与。
   - 配送結果は終了コードではなく永続化された証跡に基づき `refused` / `queued` / `consumed` / `unknown` の 4 状態で記録します。

---

## 対応プラットフォーム

| プラットフォーム | 連携方式 | 状態 | 備考 |
| :--- | :--- | :--- | :--- |
| **DSH デスクトップ** | `plugins/dsh-plugin-harbor/` + `tools/reach_dsh.py` | 実機検証済 | セッション識別・選択カード・新規ウィンドウ作成に対応 |
| **Antigravity** | `tools/antigravity_direct.py` + `tools/antigravity_adapter.py` | 実機検証済 | Python 標準ライブラリのみでローカル LS へ直接接続 |
| **CodexHost (Codex)** | `tools/channel.py` + `tools/host_transport.py` + `tools/host_create.py` + `tools/host_members.py` + `tools/send_codex.py` | 実機検証済 | ローカル `host-only` RPC（`auto` 同ターン補話/新規、`queue`、単一メッセージ ID 照合、非主セッション除外） |
| **Web 版 Gemini** | `extensions/web-ai-bridge/` + `tools/local_mcp_bridge/` | 実機検証済 | ブラウザキュー＋ローカル Super-MCP（ツール承認は手動維持） |
| **Cursor / Claude Code / ChatGPT** | 標準導入ガイド＋非同期ブリッジ | 拡張可能 | 専用アダプタ未内蔵（ガイド参照） |

---

## クイックスタート

コア機能は **Python 3.10+** の標準ライブラリのみで動作します（ローカル Super-MCP または DSH Harbor プラグインを使う場合のみ **Node.js 20+** が必要です）。

```bash
# 1. 分離オフラインテストを実行（実環境には一切触れません）
python run_tests.py

# 2. フル構成の Hub を初期化（MAR ルール・ロール領域・AI-BOOTSTRAP.md を生成）
python init_hub.py ./my-hub --profile full --owner "YourName"

# 3. ルール同期・チャネル設定・利用可能プラットフォームを確認
python tools/mar.py --root ./my-hub/mar status
python tools/mar.py --root ./my-hub/mar sync --write
python tools/channel_params.py
python tools/collab_send.py --list-platforms
```

CLI コマンド（`mack-init-hub`、`mack-mar`、`mack-onboard`、`mack-send` など）を仮想環境にインストールする場合：

```bash
python -m pip install .
```

> **配布形式の違い**：`pip` で入る wheel には Python CLI と内蔵テンプレートが含まれます。Node.js ローカル Super-MCP・ブラウザ拡張・DSH プラグイン・Windows セカンドデスクトップ用スクリプトも利用する場合は、`git clone` またはフルソースアーカイブ（`kit-1.2.0.zip`）をご利用ください。

---

## ドキュメント

- セットアップ ＆ 環境変数：[English (docs/en/SETUP.md)](docs/en/SETUP.md) / [简体中文 (SETUP.md)](SETUP.md)
- ガバナンス・配送ゲート・4 状態受領：[English (docs/en/GOVERNANCE.md)](docs/en/GOVERNANCE.md) / [简体中文 (GOVERNANCE.md)](GOVERNANCE.md)
- プライバシー検査 ＆ リリースゲート：[English (docs/en/SANITIZATION.md)](docs/en/SANITIZATION.md) / [简体中文 (SANITIZATION.md)](SANITIZATION.md)
- コントリビュートガイド：[CONTRIBUTING.md](CONTRIBUTING.md)
- セキュリティポリシー：[SECURITY.md](SECURITY.md)

---

## セキュリティとライセンス

- 本リポジトリはローカル運用向けのツールとテンプレートのみを提供し、AI アカウントや API キーは含みません。
- ローカル MCP のパス許可リストやコマンド検証は個人セルフホスト向けの誤操作防止ガードレールであり、マルチテナント OS サンドボックスではありません（詳細は [SECURITY.md](SECURITY.md)）。
- リリース前は `python tools/make_release.py --check-only` により、実行時ファイル除外および本文の正規表現プライバシー検査を自動実施します。
- ライセンス：**MIT License**（[LICENSE](LICENSE)）。
