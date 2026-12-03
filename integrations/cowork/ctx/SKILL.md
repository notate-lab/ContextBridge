---
name: ctx
description: 過去の作業ログ（Claude Code・Cowork・Copilot）を ContextBridge で検索する。「/ctx 探したい内容」と入力されたときに使う。過去の作業内容・判断・エラー対処を確認したいときにも使う。
---

# ctx

1. 入力から検索語を取り出す（`/ctx` の後ろの文章）。
2. contextbridge の MCP ツール `search_logs` を、query に検索語を入れて呼ぶ。
3. 返ってきた結果を、要約や言い換えをせず、そのまま表示する。
4. 「S1 を詳しく」のように頼まれたら、`get_session` にその ID を渡して読み、答える。
5. 該当がなければ、そのことだけを伝える。
