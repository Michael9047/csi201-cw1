# CSI201 CW1 小组统一代码版本

本仓库以 CSI201_CW1_Code_Test_Handoff 为当前小组代码基线。
源码与 tests 基于交接包，已合入题库可打印字符校验和活动显示名称唯一性修复，
并补充可变分值及同分 ID 排序回归覆盖。示例题库每题时限保持 30 秒。客户端、服务端和 protocol.py 应成套使用。

- [中文运行与取证说明](运行与测试说明.md)
- [代码原附英文说明](Codes/README.md)
- [实际通信协议](Codes/PROTOCOL.md)
- [代码交接记录](Codes/HANDOFF_zh.md)

本版采用换行 JSON、每题截止时结算，示例题库每题 30 秒，
使用 `answer B` 或 `answer NET001 B` 答题。

原有 PDF 和 Word 已存入 Documentation/Legacy。它们描述此前的长度前缀协议、
单事件循环、提前结算和旧 CLI，后续协作报告需要按当前代码更新。
Google Docs 协作稿为当前报告来源；最终 PDF 尚待定稿导出，不能使用 Legacy 旧稿替代。

SHA256SUMS.txt 记录当前 Codes 下交接文件的校验值。
