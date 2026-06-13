# 期货量化策略监控系统 — 项目说明书

## 项目是什么

Mac Mini 上运行的期货策略验证系统。数据源：**天勤量化（TqSdk）**。实时扫描 48 个常见期货主力合约，跨周期技术指标 + 多策略引擎。

**架构**：数据采集器（常驻后台）→ JSON 缓存 → HTTP 监控看板

## 核心文件结构

```
~/futures_system/
├── config.yaml            # 48个品种 + 天勤账号
├── data/
│   ├── scan_cache.json    # 最新扫描结果（自动刷新）
│   └── worker.pid         # 后台进程 PID
├── src/
│   ├── data_provider.py   # TqSdk 封装（订阅/数据获取）
│   ├── data_worker.py     # 后台守护进程（每60秒扫描）
│   ├── quant_strategies/
│   │   ├── base.py        # 策略基类（Signal 数据类）
│   │   ├── registry.py    # 策略自动注册/发现
│   │   ├── scanner.py     # 扫描引擎（遍历品种→调用策略）
│   │   └── strategies/
│   │       ├── guillotine_beheading.py   # 策略1：断头铡刀（已上线）
│   │       └── guillotine_enhanced.py    # 策略2：增强版（已上线）
├── dashboard/
│   ├── server.py          # HTTP 看板（端口 8766）
│   └── static/
│       ├── index.html     # 看板页面
│       ├── app.js         # 前端逻辑
│       └── styles.css     # 样式
```

## 当前运行状态

| 组件 | 状态 | 说明 |
|:--|:--|:--|
| data_worker.py | ✅ 运行中 | 60s数据采集，策略独立间隔（v1=30s, v2=900s） |
| server.py (端口8766) | ✅ 运行中 | 0.0.0.0 局域网可访问 |
| 看板 + 策略编辑器 | ✅ 可用 | 点✏️按钮编辑策略代码 |

**访问地址**：`http://192.168.31.86:8766/`

## Windows 开发环境设置（首次同步后）

项目通过 **Syncthing** 同步到 Windows（文件夹名 `futures-system`）。
同步后需要在 Windows 上安装依赖：

```bash
cd <你的同步路径>/futures_system

# 1. 创建虚拟环境（不要用 Mac 同步过来的 .venv）
python -m venv .venv
.venv\Scripts\activate

# 2. 安装依赖
pip install tqsdk pyyaml pandas numpy

# 3. 验证代码可用
python -c "import yaml, pandas, numpy; print('依赖正常')"
```

### 注意
- `.venv/` 和 `__pycache__/` 已被 `.stignore` 排除，不会同步
- `data/scan_cache.json` 和 `worker.pid` 也不同步（Mac mini 自动生成）
- 在 Windows 上修改策略文件 → 保存 → Syncthing 自动同步回 Mac mini
- Mac mini 的 worker 检测到文件变更 → 自动热重载（30秒内生效）
- 不需要在 Windows 上启动任何服务，只用来编辑代码

## 两个策略的区别

### 断头铡刀（v1）— `guillotine_beheading.py`
- 30min 空头排列（MA5<MA10<MA20，价格<MA20）
- 15min 急跌确认（MA5/MA10 最近3根K线跌超3%）
- 量比过滤（>0.8）
- 含安全过滤：RSI<30不追空、偏离MA20>5%须回测确认、天量降级

### 断头铡刀增强版（v2）— `guillotine_enhanced.py`
- v1 所有条件 + 额外要求
- 均线粘合突破（bond_pct_adaptive < 2%）
- 断头铡刀 K线形态（大阴线）
- 下跌力度 > 近期均值的 1.3倍
- 距支撑位有足够空间
- 价格加速（收盘低于前根K线低点）
- ATR_LOW 波动率过滤

## 要添加第二个策略

按你的框架，新策略只需三步：

### 步骤1：创建策略文件

继承 `BaseStrategy`：
```python
# src/quant_strategies/strategies/your_strategy.py
from ..base import BaseStrategy, Signal

@registry.register("your_strategy_name")
class YourStrategy(BaseStrategy):
    @property
    def required_timeframes(self):
        return [("30min", 3600, 20), ("15min", 900, 20)]

    def compute(self, symbol, kline_data, scan_time=""):
        k30 = kline_data.get("30min")
        k15 = kline_data.get("15min")
        signal = Signal(symbol, "做多/做空")
        # ... 计算逻辑 ...
        return signal
```

### 步骤2：注册
1. 确保文件在 `strategies/` 目录下
2. 在 `strategies/__init__.py` 中 import
3. `registry.py` 自动 scan 目录并发现

### 步骤3：配置
在 `config.yaml` 的 `strategies` 下添加：
```yaml
strategies:
  enabled:
    - guillotine_beheading
    - guillotine_enhanced
    - your_new_strategy
```

## 技术细节

### 数据格式
`kline_data` 传入策略 compute() 的是 dict[str, pd.DataFrame]：
- Key: timeframe 名称（如 "30min"）
- Value: DataFrame with columns [datetime, open, high, low, close, volume]
- 约 20 根 K 线（最新在前）

### CZCE 合约
郑州商品交易所用 2 位年格式：`MA509` 而非 `MA2509`
已在 `data_worker.py` 中自动修正。

### 数据源
TqSdk 免费版，盘后可获取历史 K 线，盘中实时推送。
依赖：`pip install tqsdk`

## 可以做的改进（按优先级）

### P0 — 重要/基础
1. ✅ server.py 改绑 `0.0.0.0` 而非 `127.0.0.1` — 让局域网可访问
2. ✅ 看板页面增加"最后更新时间"倒计时
3. ✅ 添加 launchd 自启配置（`~/Library/LaunchAgents/`）

### P1 — 策略增强
4. ✅ v1 安全过滤已补完
5. ✅ 添加新品种或调整参数（当前 48 个，可能不够）
6. ✅ 添加 MACD 底背离检测做多信号
7. ✅ 回测模块（用历史 K 线模拟扫描，验证胜率）

### P2 — 基础设施
8. ✅ 添加日志轮转（当前 data_worker.py 只 print 到 stdout）
9. ✅ 飞书推送信号（参考 `~/market_state_system/scripts/feishu_push_images.py`）
10. ✅ 看板增加品种筛选/排序功能

### P3 — 长期
11. ✅ 自评估系统：记录每次信号的后续走势，自动调参
12. ✅ 支持自定义品种列表（从配置读，不硬编码）
13. ✅ 扩展港股/美股期货品种

## 注意事项

1. **不要用 Hermes 的 `read_file` + `write_file` 来编辑 wiki 文件**（会污染内容）
2. **不要改 `data/scan_cache.json`** — 由 worker 自动覆盖
3. **CZCE 合约代码**用 2 位年（MA509 不是 MA2509）
4. **data_worker.py 重启后首次扫描约 60 秒**（依赖 TqSdk 初始数据）
5. **盘后时段信号少**是正常的，盘中（9:00-14:00, 21:00-23:00）数据才活跃
6. 修改策略文件后需清 pycache：`find ~/futures_system -name "__pycache__" -type d -exec rm -rf {} +`
7. 数据采集器和看板是分离进程，修改其中一个无需重启另一个
8. Mac Mini 的 Python 版本是 3.9

## 与原有 A 股系统的关系

同一台机器上还跑着 `~/market_state_system/`（A 股投资研报系统）：
- 端口 8765 → A 股仪表盘
- 端口 8766 → 期货看板
- 端口 9119 → Hermes Dashboard
- 独立运行，无冲突
- 飞书推送脚本在 `~/market_state_system/scripts/feishu_push_images.py`
