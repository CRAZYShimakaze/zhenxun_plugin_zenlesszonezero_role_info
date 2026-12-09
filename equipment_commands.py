from .data_source.draw_recommend_card import gen_artifact_recommend


async def send_import_instructions(import_artifact_hint):
    await import_artifact_hint.send(
        "请在PC端按以下步骤操作\n1.下载https://github.com/CRAZYShimakaze/yas/releases/download/0.1.21/yas_artifact_v0.1.21.exe\n2.打开绝区零，切换到背包驱动盘页面，将背包拉到最上面\n3.在该目录下命令行窗口输入./yas_artifact_v0.1.21.exe -f good --min-level 20命令,开始扫描\n4.扫描完成后，添加机器人为好友，将生成的good.json文件私聊发送给机器人即可。"
    )


async def show_equipment_fit(event, args, artifact_adapt):
    from . import (
        __plugin_version__,
        check_role_avaliable,
        get_enka_info,
        get_msg_uid,
        get_role_name,
    )

    msg = args[0].strip(), args[1].strip()
    uid = await get_msg_uid(event)
    if msg[1] not in ["花", "羽", "沙", "杯", "冠"]:
        return await artifact_adapt.finish("请输入正确角色名和驱动盘名称(花羽沙杯冠)...", at_sender=True)
    role = msg[0]
    pos = ["花", "羽", "沙", "杯", "冠"].index(msg[1])
    role_name = get_role_name(role)
    if not role_name:
        return
    player_info, _ = await get_enka_info(uid, update_info=False, event=event)
    roles_list = player_info.get_roles_list()
    await check_role_avaliable(role_name, roles_list, event)
    role_data = player_info.get_roles_info(role_name)
    pos_list = 0
    for index, item in enumerate(role_data["驱动盘"]):
        if item["部位"] == ["生之花", "死之羽", "时之沙", "空之杯", "理之冠"][pos]:
            pos_list = index
            break
    else:
        await artifact_adapt.finish(  # MessageSegment.reply(event.message_id) +
            f"{role_name}{pos}号位没有驱动盘！", at_sender=False
        )
    img, _ = await gen_artifact_adapt(  # MessageSegment.reply(event.message_id) +
        f"{role}驱动盘适配({msg[1]})",
        role_data["驱动盘"][pos_list],
        uid,
        role,
        pos,
        __plugin_version__,
    )
    await artifact_adapt.send(img)


async def recommend_equipment(event, args, artifact_recommend):
    from . import (
        __plugin_version__,
        artifact_list,
        check_role_avaliable,
        get_enka_info,
        get_msg_uid,
        get_role_name,
    )

    msg = args[0].strip(), args[1].strip()
    uid = await get_msg_uid(event)
    main_prop = [
        "爆伤",
        "暴击",
        "精通",
        "生命",
        "防御",
        "攻击",
        "火伤",
        "冰伤",
        "雷伤",
        "物伤",
        "风伤",
        "水伤",
        "岩伤",
        "草伤",
        "治疗",
        "充能",
    ]
    suit_list = artifact_info.get("Info")
    element = ""
    suit_name = ""
    is_suit = False
    occupy = False
    info = msg[0]
    for item in main_prop:
        if item in info:
            element = item
            info = info.replace(item, "")
            break
    if "独立" in info:
        info = info.replace("独立", "")
        occupy = True
    for item in suit_list:
        if item[:2] in info:
            suit_name = item
            info = info.replace(item[:2], "")
            break
    role = info
    pos = ["花", "羽", "沙", "杯", "冠", "套"].index(msg[1])
    if pos == 5:
        is_suit = True
    role_name = get_role_name(role)
    if not role_name:
        return
    player_info, _ = await get_enka_info(uid, update_info=False, event=event)
    artifact_pos_list = []
    if not is_suit:
        artifact_pos_list = player_info.get_artifact_list(pos)
        if not artifact_list:
            return await artifact_recommend.finish(  # MessageSegment.reply(event.message_id) +
                f"{pos}号位没有驱动盘缓存！请先执行'更新面板'指令！", at_sender=False
            )
    roles_list = player_info.get_roles_list()
    await check_role_avaliable(role_name, roles_list, event)
    role_data = player_info.get_roles_info(role_name)
    if not is_suit:
        img, _ = await gen_artifact_recommend(
            f"{role_name}{suit_name}{element}{msg[1]}推荐",
            role_data,
            artifact_pos_list,
            uid,
            role_name,
            pos,
            element,
            suit_name,
            __plugin_version__,
        )
    else:
        img = await gen_suit_recommend(
            f"{suit_name}{element}套推荐",
            role_data,
            player_info,
            uid,
            role_name,
            suit_name,
            occupy,
            __plugin_version__,
        )
    if not img:
        await artifact_recommend.finish(  # MessageSegment.reply(event.message_id) +
            "未找到符合条件的驱动盘推荐!"
        )
    return await artifact_recommend.send(  # MessageSegment.reply(event.message_id) +
        img + "注:仅根据当前缓存驱动盘进行推荐,发送'驱动盘导入'可导入背包内所有驱动盘."
    )
