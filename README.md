# amrita-plugin-ssh

给 Amrita 提供受权限约束的 SSH 访问能力：只能连预定义服务器，按权限节点授权，按隔离域分开会话。

## 它不做什么

- 不把用户给的字符串当地址用。`host` 只是别名，真实地址只从映射表来。
- 不读 `~/.ssh/config`，也不看 `OVRD_*`。尊重它们恰恰是别名被重定向到任意地址的路径。
- 不允许直连内网。未在映射表里的别名一律回答 `No such host`。
- 不区分"没有这台"和"你没有权限"。两者对外完全同构，只有审计日志里分开。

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
| `mappings_file` | 空 | 映射表 JSON 路径。留空表示没有任何可用服务器 |
| `permission_prefix` | `amrita_ssh.` | 权限节点前缀，完整节点为 `<prefix><ALIAS>` |
| `max_scopes` | `64` | 同时保留的隔离域上限，按 LRU 淘汰 |
| `idle_ttl` | `900` | 隔离域空闲多少秒后回收 |
| `max_workers_per_service` | `4` | 每个隔离域的执行线程数 |
| `max_sessions_per_service` | `8` | 每个隔离域内允许同时存在的 SSH 会话数 |
| `default_timeout` | `30` | 命令默认超时（秒） |
| `max_timeout` | `300` | 命令最大超时（秒） |
| `max_output_chars` | `8000` | 返回给模型的最大字符数 |
| `maintenance_interval` | `60` | 后台回收任务的扫描间隔（秒） |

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

别名必须匹配 `[A-Z][A-Z0-9_]*`。三条理由：合法的环境变量片段；不含点，权限节点路径不会被切成多级；不含短横线，因为短横线在环境变量名里非法，允许它等于允许一个永远配不上的键。非法别名在构造时抛，不会等到拨号才炸。

映射表是白名单本身，改动等于改授权范围，所以只从文件读，由超管维护。

## 权限

权限节点为 `amrita_ssh.<ALIAS>`，用 `lp` 授予：

```
lp user 123456 amrita_ssh.PROD_DB1
lp group 789012 amrita_ssh.PROD_DB1
```

求值是三态的，且**不继承**：

- 精确匹配节点，`amrita_ssh.*`、`amrita_ssh`、`amrita` 都不会顺带放行具体服务器；
- 不展开权限组，`default` 组里的通配不会变成隐式通道；
- deny-overrides：群或用户任一方显式 `false` 就拒绝，任一方 `true` 就允许，双方都没配才算不存在。

群消息里先查群持有、再查发言人持有，这个顺序只影响求值顺序与审计记录，不改变结果。

## 隔离域

每个请求的隔离域是 `session_id|user_id`：

- 私聊下两者一一对应，多这一段无害；
- 群里 `session_id` 只有群号，不含发言人，所以必须叠加 `user_id`——否则整个群共用一个 shell，A 的 `cd`、`sudo -i`、`export` 会原样留给 B。

每个隔离域持有独立的 `SSHService` 实例（独立的会话注册表、线程池、终端模拟器），两个域连同一台机器也不可能复用连接。

## 工具

| 工具 | 说明 |
| --- | --- |
| `ssh_exec` | 在预定义服务器上执行命令 |
| `ssh_read_file` | 读取远端文本文件，可指定字节上限 |
| `ssh_write_file` | 写入远端文本文件 |
| `ssh_list_hosts` | 列出当前请求可用的别名与来源 |

工具常加载，不做动态开关。执行侧每次查表，提示词只负责让模型知道有什么，不负责授权。

## 提示词注入

挂点是 `ChatRequestEvent`，只改 `train` 的 content，不动用户输入。注入内容只有别名与来源：

```
可用服务器（仅本次请求，均为别名）：
- PROD_DB1（群持有）
- GPU_NODE_2（来自用户 123456）
```

不写地址、端口、用户名、凭据。个人持有的条目会标明来自哪个用户 ID，且仅对当前发言人有效——执行侧仍按当前发言人重新判定。

## 主体来源

优先从 `chat_object` 的 AmritaBot 上下文取事件对象；某些路径（`/compact`、定时触发）没有挂上下文，回退到按 `session_id` 登记的主体记录。两条路都只回答"这次请求是谁发的"，权限仍然每次现查，不做缓存。

## 限制

- 没有 bot 内命令管理映射表。改映射请改文件，池会按文件与参数哈希自动重建。
- 池的淘汰是 LRU，不是按连接数计费；单个域内的连接数由 `max_sessions_per_service` 兜底。
- 审计日志只记录 alias、主体、判定原因，不记录命令内容。

## 许可

AGPL-3.0-or-later
