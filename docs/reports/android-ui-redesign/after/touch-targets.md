# 触控目标检查（uiautomator bounds，480dpi 下 48dp = 144px）

| 控件 resource-id | 文案 | 最小 宽×高 px | 高 dp | 结论 | 取证 XML |
|---|---|---|---|---|---|
| step_1 | — | 285×144 | 48 | PASS | 01_idle_step1.xml |
| step_2 | — | 242×144 | 48 | PASS | 01_idle_step1.xml |
| step_3 | — | 242×144 | 48 | PASS | 01_idle_step1.xml |
| btn_use_existing | 用现有素材直接混剪 | 984×144 | 48 | PASS | 01_idle_step1.xml |
| row_latest | — | 1104×144 | 48 | PASS | 01_idle_step1.xml |
| btn_play_latest | 播放成片 | 984×144 | 48 | PASS | 03_step3_publish.xml |
| host_render | 后台混剪 1 条（前台服务） | 1008×144 | 48 | PASS | 11_advanced_bottom.xml |
| host_cancel | 取消后台任务 | 1008×144 | 48 | PASS | 11_advanced_bottom.xml |
| host_resume | 从任务日志恢复 | 1008×144 | 48 | PASS | 11_advanced_bottom.xml |
| export_pkg | 导出迁移包（保存 ZIP） | 1008×144 | 48 | PASS | 11_advanced_bottom.xml |
| import_pkg | 导入迁移包（选择 ZIP） | 1008×144 | 48 | PASS | 11_advanced_bottom.xml |
| btn_checks | 运行契约自检 | 1008×144 | 48 | PASS | 11_advanced_bottom.xml |
| notif_button | 打开通知设置 | 1008×144 | 48 | PASS | 11b_advanced_mid.xml |
| btn_select_material | 选择素材 | 984×168 | 56 | PASS | 01_idle_step1.xml |
| advanced_toggle | — | 1104×168 | 56 | PASS | 01_idle_step1.xml |
| btn_mix_primary | 开始混剪 | 984×168 | 56 | PASS | 02_step2_idle.xml |
| btn_publish_primary | 开始发布（后台运行） | 984×168 | 56 | PASS | 03_step3_publish.xml |
| banner_confirm | — | 1104×232 | 77 | PASS | 10_manual_confirm_banner.xml |

合计 18 个可点击控件，低于 48dp 的：0 个（截断在屏幕边缘的节点不计入测量，例如 10_advanced_top.xml 中仅露出 99px 的 notif_button 已用 11b_advanced_mid.xml 的完整测量 144px 代替）。
