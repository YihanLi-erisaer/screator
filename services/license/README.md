# screator 手工发码与激活服务

CloudBase HTTP 云函数 V2（Node.js 24）提供 `POST /activate` 和 `POST /refresh`。PostgreSQL 记录兑换期限、授权时长和唯一的设备绑定。管理员通过脚本生成或吊销激活码。

## 部署到 CloudBase

1. 创建一个用于激活服务的 CloudBase PostgreSQL 环境。在该环境的 PostgreSQL SQL 编辑器执行 [schema.sql](schema.sql)。表位于私有 `screator_license` schema。云函数及管理脚本通过 CloudBase 的 HTTPS 参数化 SQL API 访问该表。数据库协议直连用于本地验证。
2. 在管理电脑上安装 Node.js 24 及依赖，然后生成签名密钥。密钥文件放在仓库之外。
   ```sh
   cd services/license
   npm ci --prefix functions/license
   (umask 077 && node admin.mjs keygen > ~/screator-license-keys.json)
   ```
3. 使用 [CloudBase CLI](https://docs.cloudbase.net/cloud-function/v2/deploy) 登录，在 `services/license` 部署 `license` HTTP 云函数。也可以通过控制台上传 `functions/license` 目录内容。配置使用 Node.js 24.14 和 10 秒执行超时。
   ```sh
   tcb fn deploy license -e "$CLOUDBASE_ENV_ID" --httpFn
   ```
4. 在云函数配置中设置 `SCREATOR_LICENSE_PRIVATE_KEY`，开启「API Key 设置」，选择该环境的服务端 API Key。CloudBase 自动注入 `TCB_ENV` 和 `CLOUDBASE_APIKEY`。签名私钥和服务端 API Key 都应保存在管理端。
5. 在 HTTP 网关将 HTTPS 自定义域名下的 `/license` 路由到该函数，采用路径前缀匹配，并为该路由关闭网关登录要求。兑换接口用激活码和设备凭据鉴权。可用网关或域名防护能力对激活入口限频。生产 URL 形如 `https://license.example.com/license`。

腾讯官方配置文档见 [HTTP 云函数](https://docs.cloudbase.net/cloud-function/v2/http-function)、[环境变量和 API Key](https://docs.cloudbase.net/cloud-function/v2/env-vars)、[网关路由](https://docs.cloudbase.net/service/routes)及[参数化 SQL API](https://docs.cloudbase.net/en/http-api/pgdb/exec-pgsql)。

## 发码与吊销

在管理电脑为脚本提供 `CLOUDBASE_ENV_ID` 和 `CLOUDBASE_APIKEY`。脚本通过 HTTPS 访问同一个 CloudBase 环境。发码时用订单号或内测编号作唯一记录。

```sh
cd services/license
node admin.mjs issue --reference SC-001 --redeem-days 30 --duration-days 365
node admin.mjs revoke <输出中的-id>
```

发码成功返回 `id` 和 `code`。记录 `id` 供售后核对，把 `code` 私发给用户。数据库只保存激活码摘要，明文在成功发码时输出一次。订单号重复时会拒绝发码。若用户丢失未兑换的码，可凭订单号查出原记录的 ID，吊销后用新编号补发。授权从首次兑换起算，兑换期限由发码时的参数控制。吊销在设备下次成功联网续验时生效，离线许可证最长有效 7 天。

## 构建和使用桌面端

构建 Windows 或 macOS 安装包前，在现有打包命令的环境中注入两个公开配置：

```sh
export SCREATOR_LICENSE_URL='https://license.example.com/license'
export SCREATOR_LICENSE_PUBLIC_KEY='<密钥文件中的-public-key>'
```

Windows PowerShell 使用 `$env:SCREATOR_LICENSE_URL` 和 `$env:SCREATOR_LICENSE_PUBLIC_KEY` 设置相同的值。打包脚本将它们嵌入 worker，已打包应用从该配置读取授权服务。已有的开发和测试构建可省略两项配置。正式发放前，用构建产物确认未激活时显示「软件激活」，并测试一个真实环境内的测试码。

用户首次激活时需要联网。同一安装重试兑换使用保存在系统凭据库中的设备凭据，另一台设备使用同一码会被拒绝。应用打开时每 24 小时尝试续验，网络故障后等待 30 分钟自动重试，也可以手动检查。签名缓存最长有效 7 天且受授权到期日限制。浏览、导入和打开素材均须持有有效授权。到期后仍可查看或导出历史、取消任务和核对在途投稿。未开始的处理阶段在校验失败后保留任务和素材，激活后可手动重试。

## 本地验证

在隔离的 PostgreSQL 测试库中运行，测试会建表、发测试码并吊销。同一测试运行中的 HTTP 服务只用于本地测试。

```sh
npm ci --prefix services/license/functions/license
SCREATOR_TEST_LICENSE_DB='postgresql://test@127.0.0.1:5432/screator_test' \
  .desktop-venv/bin/python -m unittest discover -s tests -p test_license.py -v
```

不提供测试连接串时，Python 仍会验证签名、按日续验、断网到期、授权保护和重启后的吊销状态。
