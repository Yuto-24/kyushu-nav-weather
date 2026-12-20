# 種子島の発表時刻の誤読

- ID: airport-issue-time
- Status: verified
- Scope: RJFG AUTO Part 1、1200×780、Tesseract 5.3.4
- Trigger: `issue time unreadable`、`55UTC`、`505UTC`
- Last verified: 2026-12-20、基準コミット `7b4a5be`
- Evidence: [#24 見出しと風の一括読取](https://github.com/Yuto-24/kyushu-nav-weather/pull/24)、[#25 発表時刻の調査](https://github.com/Yuto-24/kyushu-nav-weather/issues/25)

## 確認した事象

12月20日 05:05 UTCの原図で、従来のTesseract経路だけを使うと発表時刻が
`55UTC` になった。通常のYomiToku経路では同じ画像から05:05 UTCと12列を取得できた。
対象PNGのSHA-256は `df2019cf1367a681239ecb4b73954313b7c53312683539f9cb6b0b8720301617`。

## 再確認の方法と限界

AUTOの発表時刻は通常の熊本の図より4ピクセル上にあり、直下に発表元の行がある。
時刻だけの切り出しでは拡大率によっても桁落ちが起きた。日付を含む発表行を5倍に拡大してから
二値化すると `ISSUED TIME O505UTC 20 DEC 2026` と読めた。既存のOと0の扱いで
05:05 UTCとなり、12列の時刻と風の検証を通過した。

再発時には同じ原図で読取経路ごとの結果を比較する。12月18日の原図は未確認で、
この事例から当日の原因を特定することはできない。
