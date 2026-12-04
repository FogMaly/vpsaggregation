# 设备重新接入与一键配置链接

清单生成时间：2026-10-18 15:27 UTC；命令入口复检与更新：2026-10-22。以下为清单生成时登记的 24 台设备，旧设备重配链接绑定对应设备 ID；待接入设备走新建票据流程。链接不含设备密钥。表中心跳状态仍是 10 月 18 日的快照。

**当前交付的是可访问的配置入口，不代表所有设备已重新接入成功。** 离线设备需先恢复网络；两台候选 VPS 的旧隔离网络恢复仍在排查，真实群晖动态分发尚未验收。

## 怎么使用

1. 打开下表中对应设备的链接，复制命令。
2. 刷新页面后，在该设备自己的终端运行复制的命令。新版命令自动识别 root；普通用户使用 sudo 提权。下载失败会停止，不会执行下载不完整的脚本。
3. 旧设备复用 `/etc/vpsagg/node.env` 中的本机身份，核对设备 ID 和原控制地址。链接不能恢复丢失或已撤销的凭证，也不能绕过管理员审批。
4. 如显示身份丢失、控制地址不符或网络状态冲突，不要卸载或删除网络文件，保留错误信息，在管理入口处理。
5. 系统重装后的设备通过“新增设备”重新创建票据并审批。不要将另一台机器的配置或身份复制过来。

- [管理与接入入口](https://n.fogidc.com/access)
- [新增设备、创建一次性票据](https://n.fogidc.com/access?enroll=1)
- [控制机发送端安装页面](https://n.fogidc.com/enroll#name=controller-source&device_type=linux)：先在新增设备中创建同名 Linux 设备并选择存储组，取得票据后执行。仅选择控制组不能获得发送能力。
- [正式安装脚本](https://n.fogidc.com/install-node.sh)

2026-10-22 已统一节点列表复制按钮、节点详情弹窗、节点独立详情页和接入配置弹窗中的“重新配置”入口：均绑定当前节点 ID，复用原设备保存的身份，不会因为复制命令而要求重置 Token。身份文件中的控制地址必须与页面生成的控制地址一致；旧地址迁移需单独处理。验证范围及当前卡点见 [节点配置复检](./NODE_CONFIGURATION_RECHECK_20261022.zh-CN.md)。

## 逐台链接

| 设备 | 节点 ID | 当前心跳状态 | 配置入口 |
| --- | --- | --- | --- |
| HK ／ Tier 1 International Optimization Network (Jinx | `komari-d16f6c7a` | 离线 | [重新配置](https://n.fogidc.com/enroll#name=HK%20%7C%20Tier%201%20International%20Optimization%20Network%20%28Jinx&device_type=vps&mode=reconnect&node_id=komari-d16f6c7a) |
| JP2-CO-Mini 主 | `komari-5930f332` | 离线 | [重新配置](https://n.fogidc.com/enroll#name=JP2-CO-Mini%20%E4%B8%BB&device_type=vps&mode=reconnect&node_id=komari-5930f332) |
| RFCHOST 花卷 1H1G | `komari-c92f7004` | 离线 | [重新配置](https://n.fogidc.com/enroll#name=RFCHOST%20%E8%8A%B1%E5%8D%B7%201H1G&device_type=vps&mode=reconnect&node_id=komari-c92f7004) |
| 中国 伤心云 2H2G 25Mbps | `komari-efc5c048` | 离线 | [重新配置](https://n.fogidc.com/enroll#name=%E4%B8%AD%E5%9B%BD%20%E4%BC%A4%E5%BF%83%E4%BA%91%202H2G%2025Mbps&device_type=vps&mode=reconnect&node_id=komari-efc5c048) |
| 中国 棉花糖 2H2G 10M | `komari-498ccdc0` | 在线（仅心跳） | [重新配置](https://n.fogidc.com/enroll#name=%E4%B8%AD%E5%9B%BD%20%E6%A3%89%E8%8A%B1%E7%B3%96%202H2G%2010M&device_type=vps&mode=reconnect&node_id=komari-498ccdc0) |
| 日本 RFC CO Mini | `komari-5283b66c` | 离线 | [重新配置](https://n.fogidc.com/enroll#name=%E6%97%A5%E6%9C%AC%20RFC%20CO%20Mini&device_type=vps&mode=reconnect&node_id=komari-5283b66c) |
| 日本 RFC CO Mini 主 | `komari-c0fdae89` | 离线 | [重新配置](https://n.fogidc.com/enroll#name=%E6%97%A5%E6%9C%AC%20RFC%20CO%20Mini%20%E4%B8%BB&device_type=vps&mode=reconnect&node_id=komari-c0fdae89) |
| 日本AKi 1H1G1000Mbps | `legacy-ui-jp-aki-1h1g` | 在线（仅心跳） | [重新配置](https://n.fogidc.com/enroll#name=%E6%97%A5%E6%9C%ACAKi%201H1G1000Mbps&device_type=vps&mode=reconnect&node_id=legacy-ui-jp-aki-1h1g) |
| 美国 搬瓦工 2核2G 2T  | `komari-153ca70d` | 离线 | [重新配置](https://n.fogidc.com/enroll#name=%E7%BE%8E%E5%9B%BD%20%E6%90%AC%E7%93%A6%E5%B7%A5%202%E6%A0%B82G%202T%20&device_type=vps&mode=reconnect&node_id=komari-153ca70d) |
| 美国CC 垃圾线路 | `komari-52134121` | 离线 | [重新配置](https://n.fogidc.com/enroll#name=%E7%BE%8E%E5%9B%BDCC%20%E5%9E%83%E5%9C%BE%E7%BA%BF%E8%B7%AF&device_type=vps&mode=reconnect&node_id=komari-52134121) |
| 美国VPS原生双ISP- US-BGP-Plus | `komari-f74fc856` | 待接入 | [创建票据后安装](https://n.fogidc.com/enroll#name=%E7%BE%8E%E5%9B%BDVPS%E5%8E%9F%E7%94%9F%E5%8F%8CISP-%20US-BGP-Plus&device_type=vps) |
| 美国_Sad8H8G 200Mbps | `komari-085cfdcc` | 在线（仅心跳） | [重新配置](https://n.fogidc.com/enroll#name=%E7%BE%8E%E5%9B%BD_Sad8H8G%20200Mbps&device_type=vps&mode=reconnect&node_id=komari-085cfdcc) |
| 美国_Sad8H8G 200Mbps | `legacy-ui-us-sad-8h8g` | 在线（仅心跳） | [重新配置](https://n.fogidc.com/enroll#name=%E7%BE%8E%E5%9B%BD_Sad8H8G%20200Mbps&device_type=vps&mode=reconnect&node_id=legacy-ui-us-sad-8h8g) |
| 群晖 | `legacy-ui-synology` | 在线（仅心跳） | [重新配置](https://n.fogidc.com/enroll#name=%E7%BE%A4%E6%99%96&device_type=nas&mode=reconnect&node_id=legacy-ui-synology) |
| 英国 2H4G 10Gbps VeloxMedia | `komari-aafc0952` | 在线（仅心跳） | [重新配置](https://n.fogidc.com/enroll#name=%E8%8B%B1%E5%9B%BD%202H4G%2010Gbps%20VeloxMedia&device_type=vps&mode=reconnect&node_id=komari-aafc0952) |
| 英国 VeloxMedia AMD | `legacy-ui-gb-veloxmedia` | 在线（仅心跳） | [重新配置](https://n.fogidc.com/enroll#name=%E8%8B%B1%E5%9B%BD%20VeloxMedia%20AMD&device_type=vps&mode=reconnect&node_id=legacy-ui-gb-veloxmedia) |
| 荷兰 Delux 1H1G | `komari-b03c2780` | 离线 | [重新配置](https://n.fogidc.com/enroll#name=%E8%8D%B7%E5%85%B0%20Delux%201H1G&device_type=vps&mode=reconnect&node_id=komari-b03c2780) |
| 越南 1H1G 200m | `komari-e8fee3d2` | 在线（仅心跳） | [重新配置](https://n.fogidc.com/enroll#name=%E8%B6%8A%E5%8D%97%201H1G%20200m&device_type=vps&mode=reconnect&node_id=komari-e8fee3d2) |
| 韩国 Seoul BGP V3 | `legacy-ui-kr-seoul-bgp` | 在线（仅心跳） | [重新配置](https://n.fogidc.com/enroll#name=%E9%9F%A9%E5%9B%BD%20Seoul%20BGP%20V3&device_type=vps&mode=reconnect&node_id=legacy-ui-kr-seoul-bgp) |
| 香港 RFCHOST 花卷 1H2G | `komari-5ce338a7` | 离线 | [重新配置](https://n.fogidc.com/enroll#name=%E9%A6%99%E6%B8%AF%20RFCHOST%20%E8%8A%B1%E5%8D%B7%201H2G&device_type=vps&mode=reconnect&node_id=komari-5ce338a7) |
| 香港 大盘鸡 50mbps | `komari-5aa0bf13` | 在线（仅心跳） | [重新配置](https://n.fogidc.com/enroll#name=%E9%A6%99%E6%B8%AF%20%E5%A4%A7%E7%9B%98%E9%B8%A1%2050mbps&device_type=vps&mode=reconnect&node_id=komari-5aa0bf13) |
| 香港happy双十一Lv2 | `legacy-ui-hk-happy-lv2` | 在线（仅心跳） | [重新配置](https://n.fogidc.com/enroll#name=%E9%A6%99%E6%B8%AFhappy%E5%8F%8C%E5%8D%81%E4%B8%80Lv2&device_type=vps&mode=reconnect&node_id=legacy-ui-hk-happy-lv2) |
| 香港sad云50m大盘A01 | `komari-7c55dbde` | 离线 | [重新配置](https://n.fogidc.com/enroll#name=%E9%A6%99%E6%B8%AFsad%E4%BA%9150m%E5%A4%A7%E7%9B%98A01&device_type=vps&mode=reconnect&node_id=komari-7c55dbde) |
| 香港sad云50m大盘A02 | `komari-9445f8d1` | 在线（仅心跳） | [重新配置](https://n.fogidc.com/enroll#name=%E9%A6%99%E6%B8%AFsad%E4%BA%9150m%E5%A4%A7%E7%9B%98A02&device_type=vps&mode=reconnect&node_id=komari-9445f8d1) |

## 成功标准与能力缺口

2026-10-18 后续已补齐接入检查、动态分发任务页面和逐节点资格说明，入口：[动态分发](https://n.fogidc.com/distributions)。详见[交付记录](./DISTRIBUTION_CONSOLE.zh-CN.md)。本轮实机范围先收缩为控制机发送端、两台合格 VPS 与现有群晖，其他设备可暂缓重新对接。上表心跳状态仍是生成时的快照，当前能力以检查页面为准。

- 重新接入成功：身份有效、网络绑定成功、收发服务有新鲜上报，不能只看心跳。
- 主发合格：除身份和收发服务外，还须具备发布已校验文件的能力、足够磁盘空间和文件授权。
- 整体验收：控制机生成新文件 → 本次选中的 VPS → 真实群晖落盘校验；换另一台 VPS 再成功一次。
- 已补齐：保留身份重新配置、逐项接入诊断、明确安装恢复失败阶段、动态分发任务提交与候选资格说明；任务已有超时失败记录。仍需按实际票据和网络状态完成设备接入。
- 后续仍需开发：同一任务中途换主发、多级接力、大文件与缓存自动清理、网络质量调度。现有断点续传能力不能直接等同于动态分发任务自动换主发。

详细实测见 [系统复检](./SYSTEM_RECHECK_20261018.zh-CN.md)。
