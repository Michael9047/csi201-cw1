# CSI201 CW1 代码测试交接说明

这是修复后的代码与测试交接包，请小组在官方 Docker 环境中验证。
它不是最终提交包，不包含开发报告 PDF、视频或虚构贡献记录。
代码只有 CLI，使用 Python 3.12 标准库和原生 TCP socket，无需安装依赖。

## 先看这里

1. 解压，进入 Codes；server.py、client.py、protocol.py 必须放在一起。
2. 阅读 README 的启动方法和命令表，以及 PROTOCOL.md 的实际规则。
3. 使用讲师提供的官方 Docker 镜像，先跑自动测试，再用实际 CLI 人工操作。
4. 正式报告、截图、视频和测试结果由小组在官方环境实际运行后完成。

本地 macOS 测试仅用于排查，不能当作官方 Docker 测试证据。本包不声称
已通过官方 Docker 验收。镜像名、标签和最终提交安排以讲师发布内容为准。

## 本次修复

- 等待键盘输入时自动显示题目、结果和房间通知，无需按回车刷新。
- 整理房间、玩家准备状态、每题结果和最终排名的普通文本排版。
- 添加 status 与显式题号答题，例如 answer NET001 B。
- 每个答案携带房间和题号，旧题答案不会被记入新题；排队输入保留原题上下文。
- 对错误字段类型、未知操作和非法状态返回错误响应。
- 每连接使用有限发送队列和写超时，网络发送不占公共状态锁等待慢客户端。
- 统一处理 TCP 分片、合并、超长帧、无效 UTF-8/JSON 和非 JSON 数值。
- 支持合法中文及 emoji 题库；校验整数类型、全文件唯一 ID 和字符串边界。
- 题库标题、描述、题干及选项须为可打印 Unicode；描述可为空。拒绝 tab、换行、
  控制字符、零宽空格及孤立代理字符；允许可打印中文和 emoji。
- 活动用户 ID 与去首尾空格后的显示名称均须唯一，比较区分大小写。
  Alice 与“ Alice ”重名，Alice 与 alice 不重名；断线清理后 ID 和名称均释放。
- 登录前连接也会被追踪；断线唤醒等待响应；Ctrl+C 关闭监听和全部连接。
- 离开房间后忽略该房间残留事件。
- 补充标准库回归测试、真实 TCP 联调和实际命令行子进程测试。

ANSWER 增加了 room_id/question_id，必须成对更新客户端、服务端和 protocol.py，
不能与旧版混用。不是把参考附录照搬：本实现采用换行 JSON 而非长度前缀。

## 官方 Docker 操作模板

以下是模板，不是已公布的镜像名。宿主机需已安装并启动 Docker，先按讲师说明
取得镜像。如官方指南不同，优先按官方指南操作。不要自建镜像或 pip 安装包。

在解压后的 Codes 目录打开宿主机终端 A：

```bash
docker run --rm -it --name csi201-cw1-test --network none \
  --mount "type=bind,source=$PWD,target=/work,readonly" \
  --workdir /work --entrypoint /bin/sh OFFICIAL_IMAGE:TAG
```

将 OFFICIAL_IMAGE:TAG 替换为课程镜像名及标签；只读挂载代码目录。
显式覆盖 ENTRYPOINT，避免镜像默认 Python 入口尝试执行 /bin/sh。
若镜像不含 /bin/sh，使用讲师提供的入口。
容器 A 内运行：

```bash
python3 --version
python3 -B -m unittest discover -s tests -v
```

确认 Python 3.12。测试通常约 30–45 秒，生成的题库保留至少五题、每题五秒。
留日志可以在容器内运行：

```bash
python3 -B -m unittest discover -s tests -v > /tmp/test_results.txt 2>&1
```

测试命令结束后先检查退出状态和日志；显示日志本身不代表测试通过。
日志写入 /tmp，适用于 /work 只读挂载。在容器仍运行时，从宿主机保存：

```bash
docker cp csi201-cw1-test:/tmp/test_results.txt ./test_results.txt
```

退出带 --rm 的容器前必须完成复制，否则临时日志会被删除。
然后容器 A 内启动服务端：

```bash
python3 server.py --host 127.0.0.1 --port 5000 --questions questions.json
```

看到 SERVER_READY 后，在宿主机终端 B 运行：

```bash
docker exec -it -w /work csi201-cw1-test python3 client.py --server 127.0.0.1 --port 5000 --id alice --name Alice
```

宿主机终端 C：

```bash
docker exec -it -w /work csi201-cw1-test python3 client.py --server 127.0.0.1 --port 5000 --id bob --name Bob
```

全部进程都在同一官方容器内，无需映射宿主机端口。更多玩家打开更多 exec 会话，
并使用唯一用户 ID 和显示名称。5000 是示例，能改成其他可用端口。

## 人工验收

- [ ] Alice：quizzes、create network-basics，记下房间号。
- [ ] Bob：rooms、join 房间号；两边 players 看到正确成员、房主和准备状态。
- [ ] 不准备、非房主或仅一人时 start 应被拒绝；所有人 ready 后房主 start。
- [ ] 不输入任何内容，新题仍自动显示；核对当前题号后 answer B。
- [ ] 显式 answer 当前题号 B；重复作答应被拒绝，不能覆盖第一次。
- [ ] 故意答错、留空、超时，核对每题结果和累计分数；不提前公布正确答案。
- [ ] 完成五题，核对最终分数和同分按 ID 升序的排名。
- [ ] 十个实际 CLI 客户端在线，建两个房间分别运行，检查互不串题、串分。
- [ ] 等待中退出房主，剩余玩家收到新房主；比赛中退出一人，其余玩家继续。
- [ ] 客户端 Ctrl+C 不影响服务端；空房间消失；重复 ID 或去首尾空格后重名被拒绝，断线后释放。
- [ ] 服务端 Ctrl+C 后客户端报告断线并退出；原端口可重新启动。
- [ ] 跑完整自动测试，覆盖损坏消息、错误字段、分片/合并及慢发送等场景。
- [ ] 更换你们自己的合法题库、端口、相对路径再运行，避免只验证示例配置。

默认示例每题 30 秒，五题约 150 秒。服务器不会因为全部玩家提前回答就提前关题。
只要房间还有至少一人就保留；已经开始的比赛即使只剩一人也继续。
最后一人离开才关闭并删除房间，唤醒该房间的比赛线程退出。
线程绑定原房间对象并检查身份，旧房间号复用不会让旧线程影响新房间。
计时以服务器单调时钟为准；终端仅显示配置的时限，不提供动画倒计时。

## 失败时请反馈

官方镜像名和标签、python3 --version、准确启动命令、复现步骤、预期/实际结果、
完整 traceback 或测试日志。不要只截一行 FAIL，也不要把本地结果当 Docker 结果。

## 最终提交还缺什么

- 与实现一致的 Development_Documentation.pdf：需求到设计、实现、验证的追踪表，
  架构、数据、实际协议、并发计时、部署、测试结果、缺陷分析、可靠性和限制。
- A4 单栏、11 pt、编号标题、页码、IEEE 引用，正文建议 12–18 页。
- 小组按讲师 AI 使用规定亲自完成正式测试、截图、图示和视频，并理解所有代码。
- 不超过十分钟的视频，覆盖 Tasks 1–5，每名成员有实质讲解或演示。
- 真实贡献表（总计 100%）、仓库记录、分工和测试证据。
- 按任务书放 Codes/ 与 Documentation/Development_Documentation.pdf，再按
  Learning Mall 的最终命名和安排提交；本交接包不冒充该最终提交包。
- 提交前移除缓存、虚拟环境、IDE 文件、测试产物；不放 Docker 镜像或 Dockerfile。

已知限制：无密码认证/TLS、无成绩持久化/断线续玩，也不提供生产级抗攻击能力。
终端事件可能与正在键入的字符同行；不同字体下中文/emoji 表格宽度可能有差异。
以上限制要在报告中如实说明。
