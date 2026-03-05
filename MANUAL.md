# Polymarket Bot 起動マニュアル

## バックグラウンド起動（推奨）

コンソール画面なしでバックグラウンド動作します。

### 起動
```
start.bat をダブルクリック
```
または Cursor ターミナルから:
```
start.bat
```

### 停止（グレースフル）
```
stop.bat をダブルクリック
```
- `logs/bot.stop` ファイルを作成 → Bot が次のループで検知して Telegram に停止通知を送ってから終了
- 30秒待っても終了しない場合は強制終了

### 状態確認
```
status.bat をダブルクリック
```
- 実行中 / 停止中 の判定 + 最新ログ20行を表示

---

## フォアグラウンド起動（デバッグ用）

コンソールにログを流しながら実行:
```
python main.py
```
停止: `Ctrl+C`

---

## ログ確認

| ファイル | 内容 |
|----------|------|
| `logs/bot.log` | メインログ（5MB でローテーション、最大3世代） |
| `logs/trades.jsonl` | 全取引記録（JSON Lines形式） |
| `logs/bot.pid` | 起動中のプロセスID（停止後は自動削除） |
| `logs/bot_stdout.log` | バックグラウンド時の stdout |
| `logs/bot_stderr.log` | バックグラウンド時の stderr |

ログをリアルタイム確認（PowerShell）:
```powershell
Get-Content logs\bot.log -Wait -Tail 50
```

---

## 注意事項

- **二重起動防止**: `bot.pid` が存在する状態で `start.bat` を実行するとエラーになる
- **PC再起動後**: `start.bat` を再実行する（自動起動は未設定）
- **異常終了後**: `logs/bot.pid` が残る場合は手動削除してから `start.bat`
- **API認証エラー**: Bot が自動で再認証を試みる（長時間稼働に対応）

---

## 緊急停止

stop.bat が使えない場合:
```
taskkill /F /IM pythonw.exe /T
```
その後 `logs/bot.pid` を手動削除。
