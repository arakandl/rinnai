# systemd セットアップ手順（`nichicon-ess.service` 共存構成）

`nichicon-ess.service` が `0.0.0.0:3610`（例: `vlan10` の `192.0.2.41/24`）を使用している場合、ECO ONE 用サービスは **`vlan10` の専用セカンダリ IP（例: `192.0.2.42/32`）** に UDP 3610 をバインドして稼働させます。

`/32` を使うことで `192.0.2.0/24` の既定送信元 IP（`192.0.2.41`）は維持され、再起動後も `nichicon-ess.service` との干渉を避けられます。`/etc/netplan/` は編集せず、`rinai-ecoone.service` の `ExecStartPre` で `192.0.2.42/32` を自動付与します。

## 1. セカンダリ IP の付与とルート確認

```bash
sudo /usr/sbin/ip addr replace 192.0.2.42/32 dev vlan10
ip -br addr show vlan10
ip route get 192.0.2.33   # src 192.0.2.41 であることを確認
```

## 2. `.env` とバックアップ先を作成

```bash
cd /path/to/rinai
cp .env.example .env
chmod 600 .env
mkdir -p /path/to/backups
# .env を編集して RINAI_TARGET_IP / RINAI_BIND_IP / RINAI_DB_PATH / RINAI_BACKUP_DIR を設定
```

## 3. 読取専用ディスカバリで疎通確認

```bash
PYTHONPATH=src python3 scripts/discover.py --target 192.0.2.30 --bind-ip 192.0.2.42
```

同時に `nichicon-ess.service` が正常であることを確認します：

```bash
curl -s http://127.0.0.1:8100/api/status | python3 -m json.tool | head -n 10
```

## 4. systemd サービスを登録・起動

`deploy/rinai-ecoone.service` 内の `youruser`、`/path/to/rinai`、`192.0.2.42/32` を環境に合わせて書き換えてから配置します：

```bash
sudo cp /path/to/rinai/deploy/rinai-ecoone.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now rinai-ecoone.service
sudo systemctl status rinai-ecoone.service
```

## 5. 動作確認

```bash
# ヘルスチェック
curl -s http://127.0.0.1:8101/api/health

# CLI ステータス
python3 /path/to/rinai/scripts/ecoone_cmd.py status

# 閲覧専用 Web UI
# ブラウザで http://<ホストIP>:8101/ を開く
```
