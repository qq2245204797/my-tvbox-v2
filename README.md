# TVBox 全融合自动更新源

融合 **fswws/tvbox-source** + **junhong044/tvbox-ysc-config** + **vodtv/api** 三个项目能力：

- **点播配置**：19 个国内 TVBox/影视仓 源 + 海外源提取，自动清洗校验合并
- **vodtv API**：37 个 provide/vod API 端点自动检测可用性，转为 TVBox site 条目
- **直播源**：14 个直播源（国内+海外），频道归一化、合并去重
- 每天自动更新，失效源自动替换

## 订阅地址

| 类型 | 地址 |
|------|------|
| **配置地址（单仓聚合）** | `https://fastly.jsdelivr.net/gh/qq2245204797/my-tvbox-v2@main/output/tvbox.json` |
| **配置地址（多仓订阅）** | `https://fastly.jsdelivr.net/gh/qq2245204797/my-tvbox-v2@main/output/多仓订阅.json` |
| **直播地址（txt）** | `https://fastly.jsdelivr.net/gh/qq2245204797/my-tvbox-v2@main/output/live.txt` |
| **直播地址（m3u）** | `https://fastly.jsdelivr.net/gh/qq2245204797/my-tvbox-v2@main/output/live.m3u` |

## 使用方法

1. **影视仓/TVBox** → 设置 → **配置地址** → 填入上面「单仓聚合」地址
2. → **直播地址** → 填入上面「直播 txt」地址
3. 确定 → 返回首页

## 自动更新机制

- 每天北京时间 **10:00** 自动运行
- 也可在 Actions → Run workflow 手动触发
- 脚本自动检测点播源 + vodtv API + 直播源，结果提交回仓库
- 失败源自动回退上次缓存

## 自定义配置源

编辑 `config/sources.json`，按格式增删改：

```json
{
  "id": "mysource",
  "name": "我的源",
  "urls": ["https://example.com/tv", "https://backup.example.com/tv"]
}
```

编辑 `config/live_sources.json` 添加直播源，编辑 `config/vodtv_apis.json` 添加 API 端点。

## 目录结构

```
config/
  sources.json       点播源池
  live_sources.json  直播源池
  vodtv_apis.json    vodtv API 端点
scripts/
  update.py          全融合更新脚本
output/             自动生成的输出文件
```

## 免责声明

本项目仅用于学习交流，聚合的接口资源来自互联网公开分享，版权归原作者所有，请勿商用。

<!-- STATUS_START -->
<!-- STATUS_END -->
