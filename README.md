# Family Ledger

家庭记账网站，使用 Flask + SQLite + 原生 HTML/CSS/JavaScript 实现。

## 运行

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

电脑本机打开 `http://127.0.0.1:5050`。

服务默认监听 `0.0.0.0:5050`，同一局域网内的手机可以通过电脑的局域网 IP 访问，例如：

```text
http://192.168.1.100:5050
```

在 macOS 上可到“系统设置 → Wi-Fi → 详细信息”查看当前 IP 地址。请确保手机与电脑连接同一个 Wi-Fi；如果系统弹出防火墙提示，请允许 Python 接受传入连接。

监听地址和端口也可以通过环境变量覆盖：

```bash
FLASK_HOST=0.0.0.0 FLASK_PORT=5050 FLASK_DEBUG=0 python app.py
```

默认账号：admin
        admin123
