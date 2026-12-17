# Family Ledger

家庭记账网站，使用 Flask + SQLite + 原生 HTML/CSS/JavaScript 实现。

## 本地启动

Windows PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

macOS 或 Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

在本机打开 [家庭账本](http://127.0.0.1:5050/) 或 [超级管理员后台](http://127.0.0.1:5050/adminlogin)。

新数据库第一次启动时，程序为 `admin` 生成随机密码，在本地终端显示一次。也可以预先通过环境变量 `LEDGER_ADMIN_PASSWORD` 设置至少 12 个字符的初始密码。环境变量不会覆盖已有密码。

从旧版升级前请备份 SQLite 数据库。升级后的旧版超级管理员需要先在服务器本机登录，随后再次填写原密码、验证码并设置新密码。家庭成员账号密码不变。新建账号使用 12 至 128 位密码。

## 运行配置

- 默认只监听 `127.0.0.1:5050`，调试关闭。需要用其他端口或在受信任的开发网络内测试手机时，可配置 `FLASK_PORT` 和 `FLASK_HOST`。保持 `FLASK_DEBUG=0`。内置开发服务仅供本地调试。
- 未配置 `LEDGER_SECRET_KEY` 时，每次进程启动都会使用新的随机密钥，所有人需要重新登录。多进程环境应由密钥管理系统提供同一份高强度随机密钥。HTTPS 部署设置 `LEDGER_HTTPS=1`。
- 网页登录和退出表单使用防伪令牌。小程序登录接口返回的 `csrf` 需要和登录 Cookie 一起保存，后续写请求携带 `X-CSRF-Token` 头。超级管理员通过网页后台登录。
- 停用家庭管理员会使其现有会话失效，保留账本。每个家庭须保留一名可用管理员。

## 记账与导入导出

在 [记一笔](http://127.0.0.1:5050/entry) 页面，上方可用文字记账，下方可手动填写。手动转账需指定不同的转出和转入账户。文字记账默认使用今天和当前成员。

在 [导入导出](http://127.0.0.1:5050/import-export) 下载 Excel 模板，或直接使用本系统导出的 CSV、Excel 文件。手机网页版入口位于“统计”下。

1. 上传一个 CSV 或 Excel（.xlsx）文件，也可以粘贴 CSV 文本。请求上限 16 MB。CSV 支持 UTF-8、GBK 和 GB18030。Excel 仅读取第一张工作表，须先将公式转换为值。
2. 第一行填写列名。必需列为日期、类型、金额、账户、成员，另可填写分类、转入账户和备注。也兼容原英文列名。日期用 YYYY-MM-DD，类型填写支出、收入或转账，金额为正数，最多两位小数。账户、成员和非空分类须与当前家庭唯一匹配。转账时，账户填写转出方，转入账户必填。
3. 点“预览导入”核对笔数和金额，确认后才会更新余额。单行错误会回滚整批导入。重复导入会新增相同流水。

网页可导出全部流水或指定月份的流水。Excel 保留日期和数值类型。CSV 使用带 BOM 的 UTF-8 编码，方便 Excel 识别中文。PDF 和 Word 包含收支、结余和单列的转账合计。PDF 优先嵌入系统中文字体，也可以通过 `LEDGER_PDF_FONT` 指定可嵌入的中文 TrueType 字体路径。

数据库位于项目根目录的 `family_ledger.db`。使用 SQLite 在线备份或关闭服务后备份数据库。流水文件无法恢复用户、账户期初余额、预算和周期模板。

## 复测

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest qa.ledger_checks
node --test qa/mini_checks.cjs
```

详见 [修复和复测记录](qa/RETEST.md)。
