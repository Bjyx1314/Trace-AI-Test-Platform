# TraceAI AI 测试用例导入接口

本文可直接交给 Cursor、Codex、Claude Code 等能够发送 HTTP 请求的 AI 工具。调用方只需提供清晰的测试场景，不需要生成判定锚点、平台用例编号或步骤序号。

> 版本：2026-12-02；`requirement_name` 必填；单次最多 500 条。

## 使用前提

- AI 运行环境可以访问你的 TraceAI 部署地址。下文使用 `https://traceai.example.test`，请替换为实际地址。
- 使用人已经登录平台，并把个人 JWT 放入环境变量 `TRACEAI_TOKEN`。
- 使用人提供了真实的归属需求名称和需求材料。需求不必预先导入平台。

不要在提示词、日志、代码仓库或共享文档中直接填写 Token。

```bash
export TRACEAI_TOKEN='<个人平台 JWT>'
curl 'https://traceai.example.test/api/auth/me' \
  -H "Authorization: Bearer $TRACEAI_TOKEN"
```

Windows PowerShell：

```powershell
$env:TRACEAI_TOKEN = '<个人平台 JWT>'
```

`/api/auth/me` 返回当前用户表示配置成功；`401` 表示 Token 缺失、无效或已过期。

## 接口

- `POST https://traceai.example.test/api/testcases/ai-import`
- `Content-Type: application/json`
- `Authorization: Bearer <平台 JWT>`
- 单次 1～500 条用例；单条最多 100 步

平台会自动选择默认项目、生成用例编号并写入用例库。`requirement_name` 只是用例的归属名称，不要求平台中已有对应需求，也不会创建需求记录。

### 顶层字段

| 字段 | 必填 | 类型 | 说明 |
| --- | --- | --- | --- |
| `requirement_name` | 是 | string | 归属需求名称，去除首尾空格后长度 1～500 |
| `cases` | 是 | array | 用例数组，1～500 条 |
| `deduplicate_by_title` | 否 | boolean | 默认 `true`；同一归属需求下存在同名用例时跳过 |

`project_id`、`requirement_id` 仅用于兼容历史调用，普通 AI 导入不要传。

### 单条用例字段

| 字段 | 必填 | 类型 | 说明 |
| --- | --- | --- | --- |
| `title` | 是 | string | 能独立说明验证目标的标题 |
| `scenario` | 是 | string | 清楚描述业务场景 |
| `steps` | 是 | array | 1～100 个操作步骤 |
| `steps[].action` | 是 | string | 具体操作 |
| `steps[].expected` | 否 | string | 唯一、可判断的步骤预期 |
| `preconditions` | 否 | string[] | 前置条件 |
| `expected_result` | 否 | string | 整体预期；省略时汇总各步骤预期 |
| `priority` | 否 | string | `P0`、`P1`、`P2`，默认 `P2` |
| `case_type` | 否 | string | `ui` 或 `api`，默认 `ui` |
| `modules` | 否 | string[] | 所属模块 |
| `platforms` | 否 | string[] | 适用端，使用平台枚举中的 key |

读取合法枚举：

```bash
curl 'https://traceai.example.test/api/enums?category=module' \
  -H "Authorization: Bearer $TRACEAI_TOKEN"
curl 'https://traceai.example.test/api/enums?category=platform' \
  -H "Authorization: Bearer $TRACEAI_TOKEN"
```

调用方不要提交 `case_id`、`seq`、`check_points`、`covered_items`、`sources`、`risk_tags` 等平台内部字段。

## 完整调用示例

```bash
curl -X POST 'https://traceai.example.test/api/testcases/ai-import' \
  -H "Authorization: Bearer $TRACEAI_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{
    "requirement_name": "订单批量导出",
    "deduplicate_by_title": true,
    "cases": [{
      "title": "导出当前筛选条件下的订单",
      "scenario": "已登录用户筛选订单后发起批量导出",
      "preconditions": ["用户已登录", "列表中存在符合条件的订单"],
      "steps": [
        {"action": "设置状态筛选条件并点击查询", "expected": "列表只展示符合条件的订单"},
        {"action": "点击导出并下载文件", "expected": "文件内容与当前筛选结果一致"}
      ],
      "priority": "P1",
      "case_type": "ui",
      "modules": ["订单"],
      "platforms": ["web"]
    }]
  }'
```

Python 示例：

```python
import os
import requests

payload = {
    "requirement_name": "订单批量导出",
    "deduplicate_by_title": True,
    "cases": [{
        "title": "导出当前筛选条件下的订单",
        "scenario": "已登录用户筛选订单后发起批量导出",
        "preconditions": ["用户已登录"],
        "steps": [{"action": "设置筛选条件并点击导出", "expected": "下载内容正确"}],
        "priority": "P1",
        "case_type": "ui",
        "modules": ["订单"],
        "platforms": ["web"],
    }],
}
response = requests.post(
    "https://traceai.example.test/api/testcases/ai-import",
    headers={"Authorization": f"Bearer {os.environ['TRACEAI_TOKEN']}"},
    json=payload,
    timeout=60,
)
response.raise_for_status()
print(response.json())
```

## 返回结果

```json
{
  "status": "ok",
  "created": 1,
  "skipped": 0,
  "requirement_id": null,
  "requirement_name": "订单批量导出",
  "requirement_title": "订单批量导出",
  "cases": [{
    "status": "created",
    "title": "导出当前筛选条件下的订单",
    "id": "case-uuid",
    "case_id": "TC-DEMO-0001",
    "reason": null
  }]
}
```

同一请求使用一个数据库事务；服务端异常时整批回滚。正常的同名跳过不影响其他用例创建。

## 常见错误

| 状态码 | 含义 | 处理方式 |
| --- | --- | --- |
| `401` | Token 缺失、无效或过期 | 重新登录并获取个人 Token |
| `403` | 账号被禁用或无权访问 | 联系平台管理员 |
| `404` | 默认项目不存在 | 由管理员在平台中创建一个项目 |
| `422` | 需求名为空、字段或数量不符合约束 | 按响应 `detail` 修正请求 |

## 可直接交给 AI 的指令

```text
请根据需求材料生成可执行测试用例，并调用 TraceAI 导入接口：

POST https://traceai.example.test/api/testcases/ai-import
Authorization: Bearer 环境变量 TRACEAI_TOKEN

执行规则：
1. 检查 TRACEAI_TOKEN 是否存在，但绝对不要输出、记录或回显 Token；
2. 调用 GET /api/auth/me 验证身份，返回 401 时停止并提醒用户重新配置 Token；
3. 读取 module 和 platform 枚举，使用已存在的 key；
4. 不查询、创建或导入需求，也不要提交 project_id、requirement_id；
5. 必须把用户提供的真实需求名称写入 requirement_name；未提供时停止并询问，不得填写占位值；
6. 每条用例包含清晰的 title、scenario、preconditions、steps、priority 和 case_type；
7. 不生成 case_id、seq、check_points、covered_items、sources、risk_tags；
8. 单次最多 500 条，默认 deduplicate_by_title=true；
9. 调用完成后汇报 created、skipped、实际 case_id 和被跳过的标题。
```
