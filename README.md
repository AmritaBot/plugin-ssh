# amrita-plugin-ssh

给 Amrita 提供受权限约束的 SSH 访问能力：访问映射表里预定义的服务器，按权限节点授权，按隔离域分开会话。

## 安装

```bash
uv add amrita-plugin-ssh
# 或
amrita plugin install amrita-plugin-ssh
```

依赖 `mcp-ssh-reloaded>=1.0.0`（提供 `SSHServicePool` 与 `ServerMapping`）。

## 配置

配置项由 uniconf 管理，可在 `.env` 中设置：

| 配置项 | 默认 | 说明 |
| --- | --- | --- |
| `enable` | `true` | 是否启用插件 |
| `mappings_file` | 空 | 映射表 JSON 路径。留空时可用服务器列表为空 |
| `permission_prefix` | `amrita_ssh.` | 权限节点前缀，完整节点为 `<prefix><ALIAS>` |
| `max_scopes` | `64` | 同时保留的隔离域上限，按 LRU 淘汰 |
| `idle_ttl` | `900` | 隔离域空闲多少秒后回收 |
| `max_workers_per_service` | `4` | 每个隔离域的执行线程数 |
| `max_sessions_per_service` | `8` | 每个隔离域内允许同时存在的 SSH 会话数 |
| `default_timeout` | `30` | 命令默认超时（秒） |
| `max_timeout` | `300` | 命令最大超时（秒） |
| `max_output_chars` | `8000` | 返回给模型的最大字符数 |
| `maintenance_interval` | `60` | 后台回收任务的扫描间隔（秒） |
| `prompt_clean_interval` | `300` | 提示符自愈扫描间隔（秒） |
| `prompt_clean_threshold` | `30` | 置信度低于该值时重置提示符检测（0~100） |

## 映射表

```json
{
  "PROD_DB1": {
    "hostname": "10.1.2.3",
    "port": 2222,
    "username": "deploy",
    "password": "...",
    "tags": ["生产", "跳板"]
  },
  "GPU_NODE_2": {
    "hostname": "10.1.2.9",
    "username": "root",
    "key_filename": "/root/.ssh/id_ed25519"
  }
}
```

也接受列表形式 `[{"alias": "PROD_DB1", "hostname": "..."}]`。

别名匹配 `[A-Z][A-Z0-9_]*`，三条理由：它是合法的环境变量片段；它保持权限节点路径为单层，点号会把路径切成多级；短横线在环境变量名里非法，带短横线的覆盖永远无法导出。非法别名在构造时即抛错。

映射表是白名单本身，改动等于改授权范围，因此只从文件读取，由超管维护。

## 权限

权限节点为 `amrita_ssh.<ALIAS>`，用 `lp` 授予：

```
lp user 123456 amrita_ssh.PROD_DB1
lp group 789012 amrita_ssh.PROD_DB1
```

求值是三态的，按节点精确匹配：

- 只有被精确授予的服务器才放行，`amrita_ssh.*`、`amrita_ssh`、`amrita` 各自独立；
- 只读成员自身的权限字典，`default` 组里的通配保持无效；
- deny-overrides：群或用户任一方显式 `false` 即拒绝，任一方 `true` 即允许，双方都未配置时视为不存在。

群消息里先查群持有、再查发言人持有，这个顺序只影响求值顺序与审计记录，判定结果一致。

## 隔离域

每个请求的隔离域是 `session_id|user_id`：

- 私聊下两者一一对应，多这一段是无害的冗余；
- 群里 `session_id` 只含群号，叠加 `user_id` 之后每人各自独立——单用群号会让整个群共用一个 shell，A 的 `cd`、`sudo -i`、`export` 会原样留给 B。

每个隔离域持有独立的 `SSHService` 实例（独立的会话注册表、线程池、终端模拟器），两个域连同一台机器时各自独立。

## 工具

| 工具 | 说明 |
| --- | --- |
| `ssh_exec` | 在预定义服务器上执行命令 |
| `ssh_read_file` | 读取远端文本文件，可指定字节上限 |
| `ssh_write_file` | 写入远端文本文件 |
| `ssh_list_hosts` | 列出当前请求可用的别名与来源 |
| `ssh_exec_async` | 后台执行命令，立即返回 `command_id` |
| `ssh_command` | 查询 / 中断 / 送入输入到后台命令 |
| `ssh_sessions` | 查看或关闭当前隔离域内的会话 |
| `ssh_probe` | 描述目标主机与工具版本，输出已脱敏 |
| `ssh_read_image` | 读取远端图片的类型、尺寸与字节数 |

工具常加载，开关状态固定。执行侧每次查表，提示词只负责让模型知道有什么，授权由执行侧负责。

## 提示词注入

挂点是 `ChatRequestEvent`，只改 `train` 的 content，用户输入原样保留。注入内容只有别名与来源：

```
可用服务器（仅本次请求，均为别名）：
- PROD_DB1（群持有）
- GPU_NODE_2（来自用户 123456）
```

地址、端口、用户名、凭据留在映射表里。个人持有的条目会标明来自哪个用户 ID，且仅对当前发言人有效——执行侧仍按当前发言人重新判定。

## 主体来源

主体来自信封。`ChatRequestEvent` 触发时把原始事件归一化成 `Envelope`，取 `actor.user_id` 与 `scope.id`，按 `session_id` 登记；工具侧再按 `session_id` 取回。

信封由平台适配层填好，插件对具体平台无感知——OneBot、Telegram 或其他适配器都走同一条归一化路径。`/compact`、定时触发这类不经过 `ChatRequestEvent` 的路径没有信封，工具会按"取不到主体即拒绝"处理，方向是关闭的。

权限每次现查，登记只承载"这次请求是谁发的"。

## 运行约束

- 映射表通过文件维护，池会按文件与参数哈希自动重建。
- 提示符检测会自愈：后台按间隔扫描，置信度跌破阈值就清空并重抓，正在执行命令的会话跳过。
- 池的淘汰按 LRU 进行，单个域内的连接数由 `max_sessions_per_service` 兜底。
- 审计日志记录 alias、主体与判定原因，命令内容留在远端。

## 许可

MIT
