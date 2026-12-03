"""测试侧业务映射图谱（方案 9，阶段五）：用例 → 页面 → 接口。

代码事实（文件/符号依赖、变更影响半径）归 Guardian，平台不扫代码建图。

子模块：
- nodes: 稳定节点 ID 生成（方案 9.3）
- builder: 节点/边幂等 upsert
- runtime_collector: 执行/录制回补 runtime 边（Case→Page、Page→API）
- expander: 影响面扩散（双向 BFS + 证据链）
- staleness: 陈旧性治理
"""
from . import nodes, builder, runtime_collector, expander, staleness  # noqa: F401
