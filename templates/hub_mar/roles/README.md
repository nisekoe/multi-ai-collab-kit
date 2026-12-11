# 角色卡

将共用工作规则放在 `core/CORE.md` 和场景包。角色卡记录该角色的定位、职责和工作边界。可参考 [角色卡模板](template.md) 和 [示例角色](../examples/cards/)。

登记到 `local/hosts.json` 的角色可以有一份或多份核心注入目标。团队跨平台共用一份核心注入文件时，设 `include_card: false`。如果还需要同步角色卡，可用 `card_target` 指向单独文件。角色卡所有者维护其中的身份设置。

## 保护身份段

用以下标记包住角色卡的身份或人格设置。

```markdown
<!-- PROTECTED:BEGIN -->
这里填角色自己的身份设置。
<!-- PROTECTED:END -->
```

其他角色通过 `mar patch` 修改协作提示时，工具会比对受保护段并保存改前快照。后续可查 `mar journal`，按写入流水回滚。
