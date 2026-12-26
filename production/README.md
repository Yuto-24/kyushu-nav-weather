# 九州 上空風・気温 — Cloudflare Pages と日次更新

固定A〜Jの疑似セクターによる九州共通A4資料を、毎日09:00・14:00の2版として更新する。GitHub ActionsがMSM/GSM取得・計算・描画を担当し、Cloudflare Pagesから生成済みHTML・PNG・PDF・JSONを配信する。Cloudflare Workerは更新状況を確認してActionsを補完起動する。ChatGPTや利用者PCの常時起動に依存しない。

## 運用状態

公開先は **https://kyushu-wx.yuto24.com**。2026-11-22に09:00・14:00版をMSMの実データで生成し、独自ドメインから画像・PDF・JSONを読み戻して確認した。2つの専用認証を接続し、Actionsの自動更新とWorkerのdispatch/Cronを有効にした。旧 `weather.yuto24.com` の接続とCNAMEは削除済み。

設定と実行の確認結果は `production/deployment.json` に記録する。初回は午後の手動公開であり、締切内の定時更新実績ではない。Workerの実環境でのstatus・GitHub読み取りは成功したが、CPU時間、Workerからのdispatch、自然Cronの実行は未確認。

GitHub repository: https://github.com/Yuto-24/kyushu-nav-weather

以前検討したVercel案は採用しない。既存NavMateとは独立したrepository、Pages project、Workerで運用し、既存MSMの起動・認証・配布物を上書きしない。source repositoryは非公開、完成した気象図の閲覧ページは公開する。

## 実行時刻

| 予報 | Actions定時実行（JST） | Worker補完確認（JST） | 出力締切 |
| --- | --- | --- | --- |
| 09:00版 | 04:03 / 04:33 | 00:15〜06:15（20分ごと） | 05:00 |
| 14:00版 | 09:03 / 09:33 | 06:15〜10:55（20分ごと） | 10:00 |

生成用ActionsのcronはUTCの `3,33 19 * * *` と `3,33 0 * * *`。Workerの設定はUTCの `15,35,55 0,1,15-23 * * *`。1本のCronで33回発火し、06:15には両版を判定する。各版の最後の機会は06:30/11:00以内の06:15/10:55となる。Workerの設定変更はGitHubマージではなく、別途承認されたデプロイ後に反映される。

Actionsは定期・手動・Worker経由のいずれも締切までに取得可能なRunを選び直す。Workerは起動が必要かどうかを当日complete MSMの初期時刻で判定する。09:00版は00:15から0000I、03:15以降は0300I、14:00版は06:15から0600I、09:15以降は0900Iを目標とする。遅着や待機後も判定の実時刻で段階を選ぶ。初期時刻の到来を配信済みの証明とはせず、実際の取得可否は既存の取得処理が確認する。

GSM、地形由来partial、旧初期時刻のMSM、未更新は補完候補とし、GitHubの実行中・待機中状態と同じ要求IDを確認して起動する。別IDの失敗履歴、日次起動回数、15分のクールダウンでは止めない。旧Runの再生成や再描画で新Run取得済みとは扱わない。06:15は共通の履歴確認後に必要な両版を別IDで送り、Actionsの待機列で公開を直列化する。

予定から遅れても同じJST日付内なら対象版を処理する。Actions定時実行はCron文字列で版を選び、GitHubのRun作成日をJST対象日とする。Run作成日と実行日が違う要求や、当日の予定より早い作成は拒否する。GitHubのschedule payloadには本来の配達予定日がないため、作成自体が翌日に遅れたイベントの元の日付は復元できない。Worker要求は予定日・版・要求IDを明示し、90分を超えて待っても当日中なら有効とする。

05:00/10:00のsource cutoffは変更しない。遅延復旧はその時刻までに入手可能だった気象データを対象に行う。補完の詳細と履歴取得不能時の扱いは [Worker運用手順](../services/weather-trigger/README.md) を参照する。

補完起動の判断では、Workerは最大4KiBの `status.json` とGitHubの実行metadataだけを読む。GRIBのダウンロード・Run探索・デコード・PNG/PDF照合は補完起動の判断に使わない。通常のHTTPアクセスからは起動できない。

GitHubの待ち時間、取得元障害、Cron配達遅延まで含めた締切保証ではない。タイムアウト18分はrunner開始後の上限であり、起動待ち時間を含まない。締切達成は候補の生成時刻から推測せず、公開先の読戻し完了時刻で確認する。

## 配信の締切判定と通知

Worker側の締切確認は[補完起動 Workerの運用](../services/weather-trigger/README.md#上空予報の締切確認)を参照。
本番で両時刻のWorker確認を検証後、旧GitHub Actionsの定期実行を無効化する。
以下は切替までのGitHub側の判定方法。


生成とは独立した `weather-deadline` が、05:00 JSTに当日の09:00版、10:00 JSTに14:00版を確認する。生成が未起動・中断でも、公開先の閲覧ページと対象版のpointer・manifest・PNG・PDF・原値JSONを照合する。正常に公開できるGSM版・地形由来のpartial版も配信済みとして扱い、より新しいMSMへの補完は続ける。

締切内に公開先の読戻しが完了した版について、生成側は日付・版・公開先に対応する確認記録をActionsのartifactに2日間保存する。締切確認の起動が遅れた場合は、現在も当日版を利用でき、この記録があれば締切内配信と判定する。締切後に当日版を初めて確認できた場合は、締切内の配信は確認不能と報告する。記録の保存と締切確認の前後関係、GitHubのスケジュール遅延・欠落により、判定や通知が遅れたり実行されない場合がある。

前日版・対象版なし・破損・読戻し不能・締切内の確認記録なしは、締切確認のActions失敗通知で知らせる。同じ日付・版の締切確認を直列化し、過去の実行と再実行を含め、すでに判定が失敗した場合は再通知しない。

更新用データを取得できなかったときや候補の後退を拒否したときは、公開先を再照合する。正常な当日版があれば維持した版と理由を生成ログに残す。自動取得で対象版がまだなければ配信待ちとして記録し、締切判定に委ねる。復元・描画・配備・公開後照合の失敗は生成側でも失敗として報告する。

## 紙面と計算

採用済みの10固定区画、各区画の代表レグ全長に沿った距離加重u/v・気温平均、9高度を維持する。9500→2500 ft MSLの順、風向は10度half-up、北360。SR22 65% Best Power、nose fairingあり、A/C OFF、MSL=PA。FuelはUS gal/minで0.001単位。紙面に経路線・レグ参照表・中点のXは表示しない。

最新の利用可能MSMを優先し、旧MSM、GSMの順に試す。一枚のモデル・初期値を混在させない。source cutoffは実生成開始時刻と対象日の05:00/10:00の早い方。地形以下と取得失敗を区別する。

詳細: `production/WEATHER_PIPELINE.md`、`production/renderer_README.md`、`output/kyushu_weather_sector_requirements.md`。

## 完成版だけを公開する

Actionsは最初に現在公開中のstatus・2枠のpointer・版manifest・PNG/PDF/原値JSONを、サイズ・SHA-256・日付を検証して復元する。対象枠を更新して他方を保持し、全体で整合する静的ディレクトリを作ってからPagesへ一括アップロードする。

取得できなかった版は差し替えず、復元不一致や描画不備のときは配備を中止する。古い図の日付を書き換えない。全公開処理は同じconcurrency groupで直列化し、同じWorker要求IDの重複とWorkerのrerunをActions側でも止める。履歴は30件ずつ最大10ページを照合し、欠落・件数変化・重複・上限超過があれば公開へ進まない。アップロード直前にJST日付、候補identity、公開元deploymentの不変を再検査する。

公開済みの当日版と、対象予報時刻・モデル・初期時刻・補間に使った予報時刻・全採用GRIBのSHA-256が一致した版は差し替えない。両版が重複なら公開先を再確認して終了し、Pagesへアップロードしない。片方だけが重複なら、その版の公開ポインタと表示時刻を保持する。同じ初期値でも採用ファイルが訂正されていれば更新対象になる。過去の公開版に比較用の記録がない場合は、通常の検証を通った候補で更新する。

同一入力で再公開する場合は、手動の `refresh` で `force_republish=true` と `publish=true` を指定する。強制指定は入力の重複判定だけを迂回する。締切・品質・後退防止の検証は引き続き適用する。

同日の同じモデルでは、古いRun、古い気象生成時刻、古い画像生成時刻への差替えを拒否する。再描画だけで古い気象データを新しく見せない。

候補の生成は公開成功ではない。静的pointerの `deadline_met` は未確定nullで、下記の対象ファイルすべての公開読戻しに成功した結果だけをworkflowの公開確認として扱う。GSMからMSMへの回復、新Runへの更新では、正常な地形除外だけを理由に古い完全値へ固定しない。

公開確認では気象ファイルに加え、トップページ・JavaScript・CSS・設定JSON・初期表示用manifestの5ファイルを実際に取得し、候補のhashと照合する。トップページは `/` を読む。HTMLは観測・固定したCloudflare Analyticsの単一挿入を末尾に1回だけ許容し、その除去後の本文全体を候補と照合する。任意のscript除去やHTML正規化はしない。`404.html` と配備設定 `_headers` は候補のローカル照合対象だが、公開先の404応答・header設定の検証済みとは扱わない。

アップロード後の再試行は5秒間隔・最大90秒の開始予算とし、正常な別status、旧pointer／閲覧用ファイルとの混在、読戻し最後のstatus変更、一時的なHTTP 404/408/429/5xx・通信切断・不完全受信に限定する。毎回statusから完全な照合をやり直し、失敗した試行のファイルは次へ持ち越さない。認証・TLS・redirect、status／pointerの不正JSON、不正パス、サイズ上限超過、immutableな気象アセットの破損は即失敗する。待機ログはstderrへ出し、公開確認JSONには混ぜない。

正常に進む全ファイル転送には、短い試行ごとの打切りを設けない。読戻し全体は300秒、全試行累計96リクエスト・128 MiBの取得上限予約で制限し、失敗した要求も予算に含める。HTTPの20秒socket timeoutに加えて受信chunkごとに期限を確認し、Actionsの確認stepも5分で停止する。90秒以内に開始した最後の完全照合は、全体300秒の範囲で継続できる。期限後の成功結果は採用しない。

CLIで同じ待機を使う場合は `verify --origin <固定URL> --expected-dir <配備したディレクトリ> --wait-seconds 90` を指定する。既定値0は一度だけの照合で、復元・アップロード直前の競合検査には待機を加えない。待機後も不一致なら、期待・観測deployment IDと、独自ドメイン／Pages標準ドメイン／その配備固有URLのstatusを比較する。アップロードが成功している場合は、既に新しい内容が公開済みでもActionsが失敗表示になるため、まず公開先を確認する。

ページURLは固定で、`?time=0900` / `?time=1400` で直接選択できる。表示は同じoriginの静的ファイルだけを読み、閲覧時に気象計算しない。Blob・R2・DBは使用しない。

## PR #5の反映と障害復旧

この再設計はPR内の実装であり、本番Workerへの配置・本番設定変更を含まない。反映には次の操作が必要となる。

1. Hosted CI、独立レビュー、CodeRabbit、未解決スレッド等の必須条件を確認し、承認後にPR #5をmainへマージする
2. main上のActionsを使用し、専用の `kyushu-weather-trigger` を既存設定のまま承認済み手順で再デプロイする。マージだけではWorkerの実行版は変わらない
3. 自然Cron、Workerのdispatch受領、Actionsの生成、公開ファイル全体の読戻しを個別に確認する。provider CPU時間は実環境で確認する

公開が更新されない場合は、まずstatusの日付・モデル・気象生成時刻とActionsの実行中状態を読む。履歴GETの一時障害はWorker内で再確認する。履歴が不明のまま送信したり、受付不明のPOSTを再送したりしない。

対象版の補完機会で回復できなかった場合は、公開先を確認したうえで `weather-daily` の `operation=refresh, trigger=manual, target_date=当日JST, slot=対象版, publish=true` を実行する。Workerの同じIDを再利用しない。main制限、source cutoff、完成版検証、公開直列化は手動復旧にも適用する。前日分を当日として公開し直さない。

## ローカル実行

Python 3.12とNode 22を使用する。repository rootで実行する。

```sh
python -m pip install -r requirements.txt
python production/weather_pipeline.py --date YYYY-MM-DD --hours 9 \
  --output /tmp/kyushu/0900.json --cache /tmp/kyushu/cache --budget-seconds 230
python production/render_daily.py --input /tmp/kyushu/0900.json \
  --output-dir /tmp/kyushu/rendered --require-date YYYY-MM-DD
python -m production.build_pages build \
  --manifest /tmp/kyushu/rendered/manifest.json \
  --previous-origin https://ACTUAL_PROJECT.pages.dev --output /tmp/kyushu/site
```

最初の空のsiteを作る場合だけ `python -m production.build_pages build --initialize-empty --output /tmp/kyushu/site` を使う。空の枠はnullを持つ実statusとして公開する。404を未更新とみなしてWorkerを動かさない。

## 外部接続と初回公開

1. Cloudflareで独立Pages project `kyushu-nav-weather` を作成する。Direct Uploadを使う。既存 `navmate` projectへこの図だけをdeployしない。
2. GitHubのこのrepositoryにVariablesを設定する: `CLOUDFLARE_ACCOUNT_ID`、`CLOUDFLARE_PAGES_PROJECT=kyushu-nav-weather`。`WEATHER_AUTOMATION_ENABLED` は初回確認までfalse。Pages Edit権限の認証をSecret `CLOUDFLARE_PAGES_TOKEN` へ設定する。実値をsourceやchatへ書かない。
3. `weather-daily` を `operation=initialize, trigger=manual, publish=true` で一度だけ実行し、空siteを公開する。この初回は `WEATHER_ORIGIN` 未設定とする。接続済みの独自ドメイン `https://kyushu-wx.yuto24.com` でHTTPSとstatusの読戻しを確認し、以後 `WEATHER_ORIGIN` に設定する。
4. `operation=refresh, slot=both, target_date=当日JST, trigger=manual, publish=true` で実生成・公開・全読戻しを確認する。画像の日付・初期値・生成時刻を確認する。利用者向け固定URLとWorkerの参照先には独自ドメインを使う。
5. `services/weather-trigger/README.md` に従い、新しいWorkerにこのrepositoryだけを対象とするGitHub Actions Read/Write認証をSecret `GITHUB_TOKEN` として接続する。Workerの `STATUS_URL` は確認済みoriginの `/status.json`、repositoryは `Yuto-24/kyushu-nav-weather`、branchはmain。配備時に認証値をログやファイルへ出さない。
6. Workerをobserveで確認後、`WEATHER_AUTOMATION_ENABLED=true` とWorkerのdispatch/Cronを有効化する。外部設定・予定時刻・実行結果を読み戻して、`production/deployment.json` の状態を更新する。

GitHubはrunner tokenを自動提供するため、Actions自身のmetadata照合用tokenを新規発行しない。WorkerからGitHubへアクセスする認証は別で、dispatchに必要な範囲だけを付与する。既存MSM用のSecretを読める・新repositoryへ転用できるとは仮定しない。

## 検証

```sh
python -m unittest discover -s production -p test_weather_pipeline.py -v
python -m unittest -v production.test_actions_job production.test_pages_publication
node --test services/weather-trigger/worker.test.mjs
node --check production/web/app.js
```

実MSM/GSM取得・採用済み180行の同値確認は実施済み。新経路ではJST対象日、Workerの起動契約、二重処理、目標初期時刻と06:15の両版判定、地形/欠損、公開の途中失敗、2枠保持、全読戻しを重点検証する。外部サービスの実行・公開・自然Cronはローカル検証とは別に確認する。

既知の失敗と設計判断は `production/infra_reuse_notes.md`、Worker固有の判断は `services/weather-trigger/README.md` に保持する。

### 空港予報

`/airports/` に九州7空港の時間別予報を表示する。前日15:00 JSTから翌日分を確認し、欠損があっても公開できる。風は対象時刻を含む気象庁の時系列予報を優先する。AMDも同じURLから取得する。気温と予想QNHには各セルで最新のMSM地上予報を使用する。

- 依存導入より先に公開済みデータを検証したうえで7空港の計14枚の画像更新を確認する。ETagがある場合は条件付き取得を行い、HTTP 304または同一SHA-256であれば採用済みの解析結果を再利用する。取得失敗時は以前の有効な予報を保持し、新規または変更があった画像だけを一時保存してハッシュ再照合を行う。
- 画像に変更がなければ、OCR用キャッシュの復元とPyTorch・YomiToku・Tesseractの準備を省略する。MSM地上予報の更新と配信内容の差分判定は引き続き行う。
- 通常版とAMDそれぞれ変更画像1枚につきYomiTokuを1回実行して空港・発表日時・Part・AMD表示・列時刻・風を読み取る。読めない箇所がある場合はTesseractにフォールバックし、同じ発表日時・修正種別・表の対象時刻を確認できた場合は不足列のみを補う。公開前に再度OCRは行わない。
- 通常版のPart 1でTesseractでも発表日時を確認できない場合は、同じ原図の発表日時の行を5倍に拡大し、二値化して1回だけ読み直す。通常版Part 1の予報開始時刻は発表時刻の次の正時が00/06/12/18 UTCであることを確認する。発表分は限定しない。各列の予報対象時刻と風を個別に検証する。
- OCRに渡した全原画像と読取結果を、採否を問わず公開リポジトリのActions成果物 `airport-ocr-<run_id>-<run_attempt>` に7日間保存する。調査時は対象実行の成果物を展開し、同じ空港・PartのPNGとJSONを照合する。JSONにはSHA-256、判定の基準日時、各経路で取得できた発表日時の文字列、採用した発表日時またはエラーが残る。原画像と診断用JSONはPagesには配信しない。保存に失敗しても予報の更新は続ける。
- 変更画像がある場合は、YomiTokuを1ジョブにつき最大1回初期化する。重みと変換済みONNXはキャッシュから再利用する。
- 通常Part 1に限り、1桁の時刻は先頭に0を補い、発表時刻と列位置から求めた時刻との一致を必須にする。風向・風速とPart 2の日付時刻は補完しない
- 空港、発表日時、修正版の識別と表の時刻対応を確認できた場合は、正常に読めた列のみ採用する。読めなかった列には既存の有効な予報を保持し、なければ従来どおりMSMを使用する。VRBは現行の数値風向・滑走路判定に変換できないため、その列のみ採用しない。部分採用と未採用列をOCR診断記録に残す。同一画像の再取得では部分採用した結果も再利用し、新しい画像が発表されるまで未採用列は再読しない。
- 起動：既存のCloudflare Workerから20分間隔で `airport-forecast.yml` を起動
- 配信：既存Pagesへ同じ排他グループで配備
- 保持：上空気象の更新では空港予報を保持し、空港予報の更新では09:00版・14:00版を保持
- 起動設定：GitHub Actions変数 `AIRPORT_FORECAST_ENABLED` を有効にした後、既存Workerを配備
- 確認：Actions実行、両方の上空気象と空港予報の公開読戻し、実際のCronを個別に確認
