# Family Ledger

家庭成员使用手机网页版记账，Flask 和 SQLite 提供后台 API，超级管理员通过网页管理家庭账号。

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

在本机打开[超级管理员后台](http://127.0.0.1:5050/adminlogin)创建家庭账号。家庭成员可通过[手机网页版](http://127.0.0.1:5050/mobile)登录。

新数据库第一次启动时，程序为 `admin` 生成随机密码，在本地终端显示一次。也可以预先通过环境变量 `LEDGER_ADMIN_PASSWORD` 设置至少 12 个字符的初始密码。环境变量不会覆盖已有密码。

从旧版升级前请备份 SQLite 数据库。升级后的旧版超级管理员需要先在服务器本机登录，随后再次填写原密码、验证码并设置新密码。家庭成员账号密码不变。新建账号使用 12 至 128 位密码。

## Docker 部署

在项目目录构建镜像并启动容器：

```bash
docker compose up -d --build
docker compose ps
```

手机网页地址为 `http://服务器IP:5050/mobile`，管理员入口为 `http://服务器IP:5050/adminlogin`。

容器使用 Gunicorn 提供 Web 服务，时区为 Asia/Shanghai，并安装中文 PDF 导出字体。SQLite 数据保存在命名卷 `ledger-data` 的 `/data/family_ledger.db` 中。重新构建镜像或重建容器时，账本数据会继续保留。请避免使用 `docker compose down -v` 删除数据卷。

可以在项目目录的 `.env` 文件中配置以下环境变量：

| 变量 | 用途 |
| --- | --- |
| `LEDGER_PORT` | 宿主机端口，默认 5050 |
| `LEDGER_SECRET_KEY` | 持久化会话密钥，可使用 `python -c "import secrets; print(secrets.token_hex(32))"` 生成 |
| `LEDGER_ADMIN_PASSWORD` | 新数据库首次初始化的管理员密码，至少 12 位 |
| `LEDGER_HTTPS` | HTTPS 反向代理部署时设置为 1，默认 0 |

未指定初始密码时，可以使用 `docker compose logs ledger` 查看新数据库的首次启动信息。部署已有账本时，请在启动容器前迁移数据库。

### 将已有账本迁移到首次部署的容器

先停止旧服务并备份原数据库，把备份命名为 `family_ledger.db` 放在 Compose 文件旁。以下命令适用于 PowerShell 和常见 Linux Shell，会检查目标卷中是否已经存在数据库，避免覆盖现有账本：

```bash
docker compose build
docker compose run --rm --no-deps -v "${PWD}/family_ledger.db:/import/family_ledger.db:ro" --entrypoint python ledger -c "from pathlib import Path; import shutil; src=Path('/import/family_ledger.db'); dst=Path('/data/family_ledger.db'); assert src.is_file() and not dst.exists(), '源数据库不存在或目标数据库已存在'; shutil.copyfile(src, dst)"
docker compose up -d
```

升级镜像时，可使用 `docker compose up -d --build`。停止服务时使用 `docker compose down`。

## 运行配置

- 默认只监听 `127.0.0.1:5050`，调试关闭。需要用其他端口或在受信任的开发网络内测试手机时，可配置 `FLASK_PORT` 和 `FLASK_HOST`。保持 `FLASK_DEBUG=0`。内置开发服务仅供本地调试。
- 未配置 `LEDGER_SECRET_KEY` 时，每次进程启动都会使用新的随机密钥，所有人需要重新登录。多进程环境应由密钥管理系统提供同一份高强度随机密钥。HTTPS 部署设置 `LEDGER_HTTPS=1`。
- 网页登录和退出表单使用防伪令牌。API 登录接口返回的 `csrf` 需要和登录 Cookie 一起保存，后续写请求携带 `X-CSRF-Token` 头。超级管理员通过网页后台登录。
- 停用家庭管理员会使其现有会话失效，保留账本。每个家庭须保留一名可用管理员。

## 统计时间

在手机网页「统计」按日、周、月或年查看收支。「账单 → 流水明细」默认显示本月，可搜索备注、分类、账户或成员，也可单独筛选日期范围。

期末净资产按当前净资产减去统计期之后的净收支估算。资产和负债没有历史快照，手动修改余额或估值会影响估算结果。预算仍按月设置，导出仍包含全部流水。

## 记账与导入导出

在手机网页「记一笔」页面，上方可用文字记账，下方可手动填写。手动转账需指定不同的转出和转入账户。文字记账默认使用今天和当前成员。

在「记一笔 → 导入流水」上传文件或粘贴 CSV。在「账单 → 导出流水」选择月份和格式后下载。

1. 上传一个 CSV 或 Excel（.xlsx）文件，也可以粘贴 CSV 文本。请求上限 16 MB。CSV 支持 UTF-8、GBK 和 GB18030。Excel 仅读取第一张工作表，须先将公式转换为值。
2. 第一行填写列名。必需列为日期、类型、金额、账户、成员，另可填写分类、转入账户和备注。也兼容原英文列名。日期用 YYYY-MM-DD，类型填写支出、收入或转账，金额为正数，最多两位小数。账户、成员和非空分类须与当前家庭唯一匹配。转账时，账户填写转出方，转入账户必填。
3. 点“预览导入”核对笔数和金额，确认后才会更新余额。单行错误会回滚整批导入。重复导入会新增相同流水。

手机网页支持导出全部流水或指定月份的流水。Excel 保留日期和数值类型。CSV 使用带 BOM 的 UTF-8 编码，方便 Excel 识别中文。PDF 和 Word 包含收支、结余和单列的转账合计。PDF 优先嵌入系统中文字体，也可以通过 `LEDGER_PDF_FONT` 指定可嵌入的中文 TrueType 字体路径。

数据库位于项目根目录的 `family_ledger.db`。使用 SQLite 在线备份或关闭服务后备份数据库。流水文件无法恢复用户、账户期初余额、预算和周期模板。

## 复测

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest qa.ledger_checks
node --test qa/statistics_checks.cjs
```

详见 [修复和复测记录](qa/RETEST.md)。
