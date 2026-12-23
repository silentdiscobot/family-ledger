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

## 运行日志

本地日志保存在项目的 `logs` 目录。自定义数据库位置后，日志跟随数据库保存在同级的 `logs` 目录。Docker 默认使用挂载卷中的 `/data/logs`。

- `access-log/YYYY-MM-DD.log` 每行保存一条 JSON 请求记录，包括请求编号、路由、方法、账号与家庭编号、状态码和耗时。
- `error-log/YYYY-MM-DD.log` 记录 HTTP 错误、登录验证失败和未处理异常。可通过 `request_id` 对照访问日志。异常只记录类型与调用位置，不记录请求正文、查询参数、邀请口令或异常原文。
- 每天按服务所在时区在零点压缩之前日期的日志，生成 `.log.gz` 文件，服务重启时补压。归档保留，不自动清理。

## Docker 部署

在项目目录构建镜像并启动容器：

```bash
docker build -t family-ledger:2.0 .
docker compose up -d
docker compose ps
```

手机网页地址为 `http://服务器IP:5050/mobile`，管理员入口为 `http://服务器IP:5050/adminlogin`。

容器使用 Gunicorn 提供 Web 服务，时区为 Asia/Shanghai，并安装中文 PDF 导出字体。SQLite 数据默认保存在部署目录下的 `data/family_ledger.db`，挂载到容器的 `/data/family_ledger.db`。重新构建镜像或重建容器时，账本数据会继续保留。

可以在项目目录的 `.env` 文件中配置以下环境变量：

| 变量 | 用途 |
| --- | --- |
| `LEDGER_PORT` | 宿主机端口，默认 5050 |
| `LEDGER_DATA_DIR` | 宿主机数据库目录，默认 `./data` |
| `LEDGER_SECRET_KEY` | 持久化会话密钥，可使用 `python -c "import secrets; print(secrets.token_hex(32))"` 生成 |
| `LEDGER_ADMIN_PASSWORD` | 新数据库首次初始化的管理员密码，至少 12 位 |
| `LEDGER_HTTPS` | HTTPS 反向代理部署时设置为 1，默认 0 |
| `LEDGER_WECHAT_APP_ID` / `LEDGER_WECHAT_APP_SECRET` | 微信开放平台网站应用凭据，用于扫码登录 |
| `LEDGER_WECHAT_OA_APP_ID` / `LEDGER_WECHAT_OA_APP_SECRET` | 可选，已开通网页授权的公众号凭据，用于微信内授权登录 |
| `LEDGER_WECHAT_CALLBACK_URL` | 已获微信平台许可的 HTTPS 回调地址，路径为 `/login/wechat/callback` |

未指定初始密码时，可以使用 `docker compose logs ledger` 查看新数据库的首次启动信息。部署已有账本时，请在启动容器前迁移数据库。

### 将已有账本迁移到挂载目录

先停止旧服务并备份原数据库，将备份命名为 `family_ledger.db`，放入配置的宿主机数据库目录（默认 `./data`）。如果该目录已有账本，请先核对数据，避免覆盖。

从旧版 Docker 命名卷迁移时，在重新创建容器之前停止原有服务，并复制原容器中的数据库。以下为 Linux Shell 示例，假设目标目录默认使用 `./data`：

```bash
docker compose stop ledger
mkdir -p data
test ! -e data/family_ledger.db && docker compose cp ledger:/data/family_ledger.db data/family_ledger.db
docker build -t family-ledger:2.0 .
docker compose up -d
```

确认复制成功再启动新版容器。升级镜像时，重新执行 `docker build -t family-ledger:2.0 .` 后使用 `docker compose up -d`。停止服务时使用 `docker compose down`。

## 运行配置

- 默认只监听 `127.0.0.1:5050`，调试关闭。需要用其他端口或在受信任的开发网络内测试手机时，可配置 `FLASK_PORT` 和 `FLASK_HOST`。保持 `FLASK_DEBUG=0`。内置开发服务仅供本地调试。
- 未配置 `LEDGER_SECRET_KEY` 时，每次进程启动都会使用新的随机密钥，所有人需要重新登录。多进程环境应由密钥管理系统提供同一份高强度随机密钥。HTTPS 部署设置 `LEDGER_HTTPS=1`。
- 网页登录和退出表单使用防伪令牌。API 登录接口返回的 `csrf` 需要和登录 Cookie 一起保存，后续写请求携带 `X-CSRF-Token` 头。创建、退出家庭等操作会刷新会话，客户端需重新获取令牌。
- 平台管理员负责创建家庭和停用、恢复账号。家庭管理员管理本家庭成员、授权和审批。手动开通账号的临时密码仅用于首次网页登录设置个人密码。

## 家庭协作

升级前备份数据库并安装项目依赖。未加入家庭时可独立记账。加入或创建家庭后，日常记账、批量导入和周期生成统一写入家庭账。原来的个人账作为历史数据保留，退出家庭后恢复独立记账。

- 在首页切换「个人」和「家庭」可统一改变统计、日历、账单、预算、资产、余额和导出的范围。个人视图按登录账号展示本人记录，家庭视图汇总全家。两个视图共用同一套流水，切换后继续保留家庭角色与权限。
- 手动、文字、导入和周期记账都只允许记到当前账号名下。任何成员都不能代记或修改他人流水。升级前的流水按账面成员唯一关联的账号归属，无法确定归属的记录保留在家庭汇总。
- 新增收入和支出默认可由本人携带，记账时无需勾选。退出家庭时统一选择是否带走副本。转账不随退出复制，历史记录沿用原归属和携带规则。
- 共用账户在个人视图中按本人收支和转账计算余额，旧的未分配期初余额及资产只计入家庭。新增账户的初始余额和新增资产归创建人。家庭预算优先使用家庭设置的限额，未设置时汇总成员相应的个人预算。
- 「我的 → 家庭协作」提供邀请、入户审批、成员与权限、家庭交接和退出。邀请在 48 小时内单次有效。必须先退出当前家庭，才能申请加入或创建新家庭。加入申请由新家庭管理员审批并分配权限。最后一位管理员退出前需完成交接，仅剩本人时可确认归档。
- 「我的 → 账本数据」提供历史合并、旧账认领、数据审批、回执和历史归档。历史数据由本人选择并经目标家庭管理员审批后入账，默认隐藏备注并仅计入历史收支。共同流水保留在原家庭，被移除的成员有 30 天领取可携带的副本。
- 「我的 → 账号与安全」提供登录信息、密码、微信解绑、设备退出、恢复码和本人账号合并。合并账号仅统一登录身份。原账号的账务资料可在「账本数据 → 历史归档」单独恢复。已加入家庭时，恢复的记录仍需申请合并。
- 家庭账号登录页仅在验证码通过但用户名或密码验证失败后显示「使用恢复码找回账号」。

### 微信登录配置

在 [微信开放平台](https://open.weixin.qq.com/) 配置网站应用和回调域。设置上表中的应用凭据和完整 HTTPS 回调地址（例如 `https://ledger.example.com/login/wechat/callback`）。Docker 部署可在 `.env` 中填写，本地运行通过进程环境变量配置。使用微信内授权时配置相应公众号凭据。

首次微信授权可验证已有账号后绑定，或新建个人账号。网站扫码和微信内授权分别绑定到同一用户。纯微信用户在微信登录后 10 分钟内可设置个人密码，解绑时须有可用的密码。账号变更后重新登录。

## 统计时间

在手机网页「统计」按日、周、月或年查看收支。「账单」默认显示本月，可搜索备注、分类、账户或成员，也可单独筛选日期范围。

期末净资产按当前净资产减去统计期之后的净收支估算。资产和负债没有历史快照，手动修改余额或估值会影响估算结果。预算仍按月设置，导出仍包含全部流水。

## 记账与导入导出

在手机网页「记一笔」页面，上方可用文字记账，下方可手动填写。手动转账需指定不同的转出和转入账户。文字记账默认使用今天和当前成员。

在「记一笔 → 导入流水」上传文件或粘贴 CSV。在「账单 → 导出流水」选择月份和格式后下载。

1. 上传一个 CSV 或 Excel（.xlsx）文件，也可以粘贴 CSV 文本。请求上限 16 MB。CSV 支持 UTF-8、GBK 和 GB18030。Excel 仅读取第一张工作表，须先将公式转换为值。
2. 第一行填写列名。必需列为日期、类型、金额、账户、成员，另可填写分类、转入账户和备注。也兼容原英文列名。日期用 YYYY-MM-DD，类型填写支出、收入或转账，金额为正数，最多两位小数。账户和非空分类须与当前家庭唯一匹配，成员须填写本人对应的成员名称。转账时，账户填写转出方，转入账户必填。
3. 点“预览导入”核对笔数和金额，确认后才会更新余额。单行错误会回滚整批导入。重复导入会新增相同流水。

手机网页支持导出全部流水或指定月份的流水。Excel 保留日期和数值类型。CSV 使用带 BOM 的 UTF-8 编码，方便 Excel 识别中文。PDF 和 Word 包含收支、结余和单列的转账合计。PDF 优先嵌入系统中文字体，也可以通过 `LEDGER_PDF_FONT` 指定可嵌入的中文 TrueType 字体路径。

数据库位于项目根目录的 `family_ledger.db`。使用 SQLite 在线备份或关闭服务后备份数据库。流水文件无法恢复用户、账户期初余额、预算和周期模板。

## 复测

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest qa.ledger_checks
node --test qa/statistics_checks.cjs
```

详见 [修复和复测记录](qa/RETEST.md)。
