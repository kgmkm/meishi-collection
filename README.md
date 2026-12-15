# 名刺コレクション (meishi-collection)

趣味でもらった友達の名刺を、**ハンドルネームとSNSアカウント主軸**で管理する自作Webアプリです。

同人イベントやオフ会でもらう名刺は、会社名や肩書きではなく「ハンドル名」と「XやYouTubeのアカウント」が本体です。既存の名刺管理アプリは仕事用に寄っていてこの軸が合わないので、自分で作りました。

## 特徴

- **人＝1レコード＋名刺は履歴**。同じ人の新しい名刺をもらったら、履歴として積み上がります。重複判定はSNSアカウントIDで行います
- **写真を撮るだけ**。スマホで表面（と裏面）を撮って送ると、四隅検出→透視補正→OCR→LLMチェックまで自動で回り、下書きとして入ります
- **LLMは勝手に直さない**。Vision LLMはOCR結果と画像を見比べて「字形の混同かも（ー→一）」のようなフラグと候補を返すだけ。確定は人間が確認画面でやります
- **SNSバッジ表示**。X / YouTube / Instagram / note / pixiv / GitHub / Bluesky / Misskey / Discord など主要サービスはアイコン付き（[Simple Icons](https://simpleicons.org/)）、それ以外は自由入力でいくらでも追加できます。取得時にURLやドメイン混じりの値を正規化して、DBには素のIDだけを保存します
- **リンク集の展開**。名刺にLinktreeやlit.linkのURLがあれば、その先をたどってSNSアカウントを自動で追加します（内訳は確認画面にフラグとして出るので、不要なものはその場で消せます）。potofu.meはボット判定で直接取得できないため、手動確認フラグを出します
- **QRコードの読み取り**。名刺のQRコードを複数検出してデコードし、URLをSNSリンクとして追加します（内訳は確認画面にフラグ表示）。QRがリンク集のURLなら、その先まで展開します
- **撮り直し / キャンセル**。確認画面から、同じレコードのまま写真を差し替えて再処理したり、下書きを削除したりできます
- **検索**。ハンドル名・よみ・所属先・肩書き・SNS・メモ・イベント名を横断検索できます
- 連絡先（電話帳）との同期はしません。趣味の名刺は趣味の場所に置く、という割り切りです

## 構成

2層構成です。

```
スマホ（ブラウザ）
   │ 写真アップロード
   ▼
PocketBase ──── DB（SQLite）＋ファイル保存＋認証＋UI配信（pb_public/）
   ▲
   │ ポーリング（数秒おきに未処理ジョブを確認）
ワーカー（Python常駐）
   ├─ 四隅検出: DocAligner LCNet100（ONNX、CPUで数十ms）
   ├─ OCR: PaddleOCR（日本語）
   └─ LLMチェック: OpenAI互換のVision対応API
```

ワーカーはPocketBaseへ「取りに行く」ポーリング型なので、**ワーカー側に外部からの接続を受ける必要がありません**。PocketBaseとワーカーは同じマシンでも、別々の場所でも構いません。

## セットアップ

### 1. PocketBaseを立てる

[PocketBase](https://pocketbase.io/) のバイナリ（動作確認: v0.40.6）を入手し、このリポジトリの `pb_public/` と `pb_migrations/` をバイナリと同じフォルダに置いて起動します。マイグレーションは起動時に自動適用され、必要なコレクション（persons / cards / sns_links / intake_jobs）が作られます。

```bash
./pocketbase serve --http 127.0.0.1:8090
```

初回起動時に表示されるURLから管理者（superuser）アカウントを作成してください。

### 2. ユーザーを作って、サインアップを閉じる

管理画面（`/_/`）の `users` コレクションで、自分用とワーカー用の2ユーザーを作成します。

そのうえで、**公開サインアップを必ず閉じてください**。管理画面で `users` コレクションの API Rules → Create rule を空（ロック）にします。デフォルトのままだと、URLを知った誰でもアカウントを作れてしまいます。

### 3. ワーカーを立てる

Python 3.12 の仮想環境を作ります（3.14 は paddlepaddle の wheel が無いため使えません。動作確認: paddlepaddle 3.3.1 / paddleocr 3.7.0）。

```bash
cd worker
python3.12 -m venv venv
venv/bin/pip install -r requirements.txt
```

四隅検出モデルを `worker/models/docaligner-lcnet100.onnx` に置きます。[kittypdf/DocAligner-ONNX](https://huggingface.co/kittypdf/DocAligner-ONNX) の `docaligner-lcnet100.onnx`（約4.8MB、SHA-256: `f4117b786e3a18470f3865c93f3c2bd69d9b998edd60f385574a5c665e79594e`）です。

ワーカー用ユーザーの認証情報を `worker/worker-cred` に書きます。

```
email=worker@example.com
password=...
```

環境変数を設定して起動します（`worker/worker.env.example` 参照）。

```bash
PB_URL=http://127.0.0.1:8090 \
LLM_BASE_URL=https://api.openai.com/v1 \
LLM_MODEL=gpt-4o-mini \
LLM_API_KEY=sk-... \
venv/bin/python worker.py
```

常駐させる場合は systemd のユーザーサービスが手軽です。

```ini
[Unit]
Description=Meishi intake worker
After=network.target

[Service]
ExecStart=/path/to/worker/venv/bin/python /path/to/worker/worker.py
WorkingDirectory=/path/to/worker
EnvironmentFile=/path/to/worker/worker.env
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
```

初回のOCR実行時にPaddleOCRのモデル（数百MB）が自動ダウンロードされます。リンク集の取得には `curl` コマンドを使います。

### 4. LLMチェックの設定

OpenAI互換で画像入力（Vision）に対応したエンドポイントなら何でも使えます。OpenAI、OpenRouterのVisionモデル、Ollama等のローカルLLMなど。作者の環境では安価なflash系モデルで**1枚あたり約0.001ドル**でした。

注意点として、名刺画像はそのAPIに送信されます。外に出したくない場合はローカルLLMを使ってください。

### 5. 使い方

PocketBaseのURLをスマホで開いてログインし、「＋追加」タブで名刺の写真（表面必須・裏面任意）と、任意でイベント名・日付・場所を入れて送信します。数分で「確認」タブに下書きが入るので、フラグの付いた箇所だけ見て確定してください。

## 置き場所のパターン

自宅サーバが無くても立てられます。価格は2026年12月時点の目安です（最新は各公式で確認してください）。

| パターン | 費用目安 | 向いている人 |
|---|---|---|
| A. 自宅サーバ/NAS＋Tailscale | 追加費用なし | 既に自宅サーバがある人。公開しないので一番気楽（作者の構成） |
| B. VPSに全部入り | 月4〜6ドル程度〜 | Linuxに慣れている人。ドメインとHTTPSは自分で用意 |
| C. [PocketHost](https://pockethost.io/)＋ワーカーは自宅PC等 | 月9.99ドル〜 | サーバ管理をしたくない人。PocketBaseだけマネージドに任せ、ワーカーは手元のPCや安いVPSで回す |
| D. Fly.io | 従量、小さい構成で月数ドル〜 | コンテナ運用に慣れている人。永続ボリューム必須 |
| E. Oracle Cloud無料枠 | 無料 | 手間を惜しまない人。無料枠の条件変更には注意 |

どのパターンでも、ワーカーはポーリング型なので「PocketBaseはクラウド、ワーカーは自宅」のような組み合わせができます。逆に、ワーカーまで含めて1台に置くのが一番単純です。

## セキュリティ上の注意

友達の名刺は個人情報です。置き場所を選ぶときは次を守ってください。

- **公開サインアップを閉じる**（上記セットアップ2）。これを忘れると誰でも入れてしまいます
- インターネットに公開する場合はHTTPS必須。可能ならTailscale等の閉域ネットワーク内に置くのが安全です
- バックアップは `pb_data/` フォルダごとコピーすれば済みます。定期的に取りましょう
- `worker-cred` とAPIキーは権限600で保管し、リポジトリにコミットしないでください

## ライセンスとクレジット

MIT License（LICENSE参照）。

- [PocketBase](https://pocketbase.io/)（MIT）
- [DocAligner](https://github.com/DocsaidLab/DocAligner)（Apache-2.0）— 四隅検出
- [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR)（Apache-2.0）— OCR
- [Simple Icons](https://simpleicons.org/)（CC0）— SNSアイコン（BOOTH / Skeb は未収録のため色ドットで代替）
- [zxing-cpp](https://github.com/zxing-cpp/zxing-cpp)（Apache-2.0）— QRコードのデコード
