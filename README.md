# AI 落地系统 V2.3

> 单仓全栈演示参考实现（FastAPI + SQLite + 原生 JS，无前端构建步骤）。MIT 协议，见 [LICENSE](LICENSE)。
> 库内客户、发票、金额、账号等均为虚构演示数据；接入真实外发通道、大模型、电子签、发票查验等外部服务时，需自行准备凭据并自行承担合规责任。

面向财税/企业服务公司的「AI 落地系统」：客户档案智能管理、经营数据自动分析、销售线索智能识别、新媒体内容智能生成，V1.1 补齐客户消息漏回预警、跟进节奏自动化、客户档案交接、企业知识库与带出处问答；V1.2 补客户只读门户、客户版经营月报与推送队列、发票 PDF/OFD 智能解析入账、移动端全局适配；V1.3 补真实外发通道、知识库混合检索、语音转写、发票红冲/作废识别拦截；V1.4 跑通 faster-whisper 本地转写、企业微信机器人真投递、WeKnora 外部知识源对接；V2.0 补齐多账套切换、部门/数据范围权限、开放 API 与出站 webhook、备份容灾与恢复演练、合同电子签、门户自助上传票据；V2.1 做实账套月报对账单、开放 API 写入、第三方 CA 电子签适配、备份异地同步。

## 快速开始

```bash
sudo apt-get install -y tesseract-ocr tesseract-ocr-chi-sim   # 首次：OCR 引擎
pip install -r backend/requirements.txt                        # Python 依赖
python3 scripts/gen_fixtures.py                                # 可选：还原测试样本
bash run.sh start        # http://127.0.0.1:8099
```

环境变量参考 [.env.example](.env.example)；生产部署务必替换 `APP_SECRET`。
演示账号：`admin/admin123`（管理层）、`kuaiji/123456`（会计）、`xiaoshou/123456`（销售）、`xinmeiti/123456`（新媒体）、`shishi/123456`（实施）。

## 测试

```bash
python3 scripts/gen_fixtures.py
cd backend
APP_DATA_DIR=/tmp/rel-test APP_SCHEDULER=0 APP_BACKUP=0 python3 -m pytest tests -q
```

当前基线：**117 passed / 1 skipped**。

## 开源说明

- **仓库内容**：`backend/`（FastAPI 应用 + 集成测试）、`frontend/`（原生 SPA + 客户门户）、`docs/`（接口/架构/口径/操作/运维文档）、`scripts/`（演示数据与测试样本生成脚本）、Dockerfile / docker-compose / Makefile / run.sh。
- **未纳入仓库**：运行期数据库、上传/导出/备份/演练/电子签证据目录、faster-whisper 模型（约 460MB，按需下载）、演示截图、Python 缓存与日志；首次启动自动建库并写入演示数据。测试用二进制样本由 `scripts/gen_fixtures.py` 从内置 base64 还原。
- **外部集成均为适配位**：SMTP/企业微信机器人、OpenAI 兼容大模型、WeKnora 外部知识库、第三方 CA 电子签、发票真伪查验通道，凭据均在后台「系统设置」中填写，不写入源码；未配置时功能保持待发送/不可用并如实报错，不返回假成功。
- **免责声明**：本项目仅作技术演示与二次开发参考，不构成财税、法律或合规建议；正式商用前请自行完成数据安全、权限、留存与外部服务合规评审。
