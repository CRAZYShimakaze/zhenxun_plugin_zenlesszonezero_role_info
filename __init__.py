import copy
from datetime import datetime
import os
from pathlib import Path
import random
import re
import shutil
import time

import httpx
import nonebot
from nonebot import Driver, on_command, on_message, on_regex
from nonebot.adapters.onebot.v11 import (
    Bot,
    GroupMessageEvent,
    Message,
    MessageEvent,
    MessageSegment,
)
from nonebot.adapters.onebot.v11.permission import GROUP, PRIVATE
from nonebot.params import CommandArg, RegexGroup
from nonebot.permission import SUPERUSER
from nonebot.plugin import PluginMetadata
from nonebot_plugin_apscheduler import scheduler

from zhenxun.configs.utils import PluginExtraData
from zhenxun.services.log import logger
#from zhenxun.plugins.call import capture
from zhenxun.utils.enum import PluginType
from zhenxun.utils.exception import AllURIsFailedError

# 金币扣费装饰器已停用
from .utils.panel_ranks import get_panel_ranks
from .battle_records import BATTLE_COMMAND_PATTERN, build_battle_report, parse_battle_command
from .data_source.draw_artifact_card import draw_artifact_card
from .data_source.draw_recommend_card import gen_artifact_recommend
from .data_source.draw_role_rank_card import draw_role_rank_card
from .data_source.draw_role_card import draw_role_card, pos_name
from .data_source.draw_update_card import draw_role_pic
from .utils.card_utils import (
    PlayerInfo,
    get_name_by_id,
    group_info_path,
    json_path,
    load_json,
    other_path,
    player_info_path,
    save_json,
)
from .utils.image_utils import image_build, load_image
from .utils.json_utils import get_message_at
from .utils.rank_utils import collect_role_rank_entries

__plugin_meta__ = PluginMetadata(
    name="绝区零角色面板",
    description="绝区零角色面板",
    homepage="https://github.com/CRAZYShimakaze/zhenxun_plugin_zenlesszonezero_role_info",
    usage="""
    查询橱窗内角色的面板
    指令：
        绝区零绑定UID/uidXXX
        绝区零解绑
        XX面板 (例:星见雅面板、星见雅面板@CRAZYShimakaze、星见雅面板104442596)
        米游社更新绝区零面板
        式舆 / 式舆上期
        危局 / 危局上期
        更新/刷新绝区零面板 (uid)
        绝区零角色排行
        XX排行默认查评分 (例:星见雅排行、星见雅评分排行)
        最强XX (例:最强星见雅)
        最菜XX
        驱动盘榜单
        群驱动盘榜单
        重置最强XX (仅超级用户可用)
        检查绝区零面板更新 (仅超级用户可用)
    """.strip(),
    extra=PluginExtraData(
        author="CRAZYSHIMAKAZE",
        version="0.2.14",
        plugin_type=PluginType.NORMAL,
    ).to_dict(),
)
__zx_plugin_name__ = __plugin_meta__.name
__plugin_version__ = __plugin_meta__.extra.get("version")


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))

enka_url = "https://enka.network/api/zzz/uid/{}"
headers = {"User-Agent": "Miao-Plugin/3.0"}
api_url = [enka_url]
bind = on_regex(r"(?:绝区零绑定|绑定绝区零).*?(\d+)", priority=5, block=True)
unbind = on_command("绝区零解绑", priority=5, block=True)
card_list = on_command("绝区零角色排行", priority=4, block=True)

driver: Driver = nonebot.get_driver()

get_card = on_regex(r"(.*)面板(.*)", priority=4, block=False)
group_best = on_regex(r"^(最强|群最强)(.*)", priority=4)
group_worst = on_regex(r"^(最菜|群最菜)(.*)", priority=4)
ROLE_RANK_PATTERN = re.compile(r"^(.+?)(?:评分(?:排行|榜单)|排行)$")


async def is_role_rank(event: GroupMessageEvent) -> bool:
    match = ROLE_RANK_PATTERN.search(str(event.get_message()))
    return bool(match and get_role_name(match[1].strip()))


role_rank = on_regex(
    ROLE_RANK_PATTERN.pattern,
    rule=is_role_rank,
    permission=GROUP,
    priority=4,
    block=True,
)
artifact_adapt = on_regex("(.*?)([123456])适配", priority=4)
artifact_recommend = on_regex("(.*?)([123456套])推荐", priority=4)
artifact_list = on_command("驱动盘榜单", aliases={"驱动盘排行"}, priority=4, block=True)
group_artifact_list = on_command("群驱动盘榜单", aliases={"群驱动盘排行"}, priority=4, block=True)
reset_best = on_command("重置最强", permission=SUPERUSER, priority=3, block=False)
check_update = on_command("检查绝区零面板更新", permission=SUPERUSER, priority=3, block=True)
import_artifact = on_message(permission=PRIVATE, priority=1, block=False)
# import_artifact = on_notice(priority=1, block=False)
import_artifact_hint = on_command("驱动盘导入", priority=4, block=True)
check = on_command("zzzck", permission=SUPERUSER, priority=4, block=True)
nickname_json = load_json(path=f"{json_path}/nickname.json")

client = httpx.AsyncClient(timeout=120)

mys_update_panel = on_command("米游社更新绝区零面板", priority=3, block=True)
battle_record = on_regex(BATTLE_COMMAND_PATTERN, priority=3, block=True)
_battle_record_users: set[int] = set()
_mys_panel_users: set[int] = set()
_mys_panel_uids: set[str] = set()


async def _update_panel_from_mys(event: MessageEvent) -> str | Message:
    from ..mys_sign.data_store import load_user
    from ..mys_sign.mys_api import MysAPI
    from .mys_sync import sync_single_zzz_uid, select_zzz_role, get_uid_binding

    if event.user_id in _mys_panel_users:
        return "你的绝区零面板正在更新中，请稍候"
    try:
        user = load_user(event.user_id)
    except Exception:
        return "读取米游社账号失败，请重新扫码登录"
    if not user:
        return "请先发送「扫码登录」绑定米游社账号"
    try:
        role = select_zzz_role(user, get_uid_binding(event.user_id))
    except ValueError as error:
        return str(error)
    except Exception:
        return "读取绝区零绑定信息失败，请稍后重试"
    uid = str(role["game_uid"])
    if uid in _mys_panel_uids:
        return "该 UID 的绝区零面板正在更新中，请稍候"
    try:
        cache_path = Path(player_info_path) / f"{uid}.json"
        if cache_path.exists():
            cached = load_json(cache_path)
            updated_at = cached.get("玩家信息", {}).get("更新时间")
            if updated_at:
                elapsed = (
                    datetime.now() - datetime.strptime(updated_at, "%Y-%m-%d %H:%M:%S")
                ).total_seconds()
                if 0 <= elapsed < 60:
                    return f"{int(60 - elapsed) + 1}秒后可再次更新!"
    except (ValueError, TypeError, OSError, AttributeError):
        return "读取绝区零面板缓存失败，已保留原文件"

    async def notify_captcha(link: str) -> None:
        await mys_update_panel.send(
            MessageSegment.reply(event.message_id)
            + "更新绝区零面板需要完成验证码，请在 3 分钟内打开链接：\n"
            + link
            + "\n验证完成后将自动继续更新"
        )

    _mys_panel_users.add(event.user_id)
    _mys_panel_uids.add(uid)
    api = None
    try:
        api = MysAPI()
        result = await sync_single_zzz_uid(event.user_id, user, api, notify_captcha)
        if result.status != "synced":
            return f"绝区零面板更新失败：{result.error}"
        player_info = PlayerInfo(uid)
        roles = list(result.role_names)
        try:
            await check_artifact(event, player_info, roles, uid, True)
            if any("评分" not in player_info.get_roles_info(name) for name in roles):
                return f"绝区零角色信息已更新，共 {result.role_count} 个角色；部分驱动盘评分未能生成，请更新角色资源后重试"
        except Exception:
            return f"绝区零角色信息已更新，共 {result.role_count} 个角色；驱动盘评分和榜单重建失败，请稍后重试"
        suffix = f"\n绝区零面板更新完成，共更新 {result.role_count} 个角色，已同步驱动盘及榜单"
        if result.skipped_count:
            suffix += f"；另有 {result.skipped_count} 个角色暂未收录，已保留其旧缓存"
        try:
            image = await draw_role_pic(uid, roles, player_info)
        except Exception:
            return suffix.strip() + "，更新图生成失败，可直接查询角色面板"
        return image + suffix
    except Exception:
        return "绝区零面板更新失败，请稍后重试"
    finally:
        try:
            if api is not None:
                await api.close()
        finally:
            _mys_panel_users.discard(event.user_id)
            _mys_panel_uids.discard(uid)


@mys_update_panel.handle()
async def _handle_mys_update_panel(event: MessageEvent):
    result = await _update_panel_from_mys(event)
    await mys_update_panel.finish(MessageSegment.reply(event.message_id) + result)


async def _query_battle_record(event: MessageEvent) -> str | MessageSegment:
    query = parse_battle_command(event.get_plaintext())
    if query is None:
        return "请使用「式舆」或「危局」，可在前后加「上期」"
    if event.user_id in _battle_record_users:
        return "你的绝区零战绩正在查询中，请稍候"
    try:
        from ..mys_sign.data_store import load_user
        from ..mys_sign.mys_api import MysAPI
        from .mys_sync import get_uid_binding, select_zzz_role

        user = load_user(event.user_id)
        if not user:
            return "请先发送「扫码登录」绑定米游社账号"
        role = select_zzz_role(user, get_uid_binding(event.user_id))
    except ValueError as error:
        return str(error)
    except Exception:
        return "读取米游社账号或绝区零绑定信息失败，请稍后重试"

    async def notify_captcha(link: str) -> None:
        await battle_record.send(
            MessageSegment.reply(event.message_id)
            + "查询绝区零战绩需要完成验证码，请在 3 分钟内打开链接：\n"
            + link
            + "\n验证完成后将自动继续查询"
        )

    _battle_record_users.add(event.user_id)
    try:
        api = MysAPI()
        try:
            data = await api.get_zzz_battle_records(
                user,
                uid=str(role["game_uid"]),
                region=str(role["region"]),
                kind=query.kind,
                schedule_type=query.schedule_type,
                captcha_notifier=notify_captcha,
            )
        finally:
            await api.close()
        report = build_battle_report(
            query.kind, data, uid=str(role["game_uid"]),
            nickname=str(role.get("nickname") or "绳匠"),
            schedule_type=query.schedule_type,
        )
        try:
            from .battle_render import render_battle_report

            return MessageSegment.image(await render_battle_report(report))
        except Exception as error:
            logger.warning(f"绝区零战绩图片生成失败: kind={query.kind}, error={type(error).__name__}")
            if report["empty_message"]:
                return report["empty_message"]
            summary = "\n".join(f"{item['label']}：{item['value']}" for item in report["metrics"])
            return f"{report['title']}（{report['period']}）\n{summary}\n战绩已获取，图片生成失败，请稍后重试"
    except RuntimeError as error:
        return f"绝区零战绩查询失败：{error}"
    except Exception as error:
        logger.warning(f"绝区零战绩查询失败: kind={query.kind}, error={type(error).__name__}")
        return "绝区零战绩查询失败，请稍后重试"
    finally:
        _battle_record_users.discard(event.user_id)


@battle_record.handle()
async def _handle_battle_record(event: MessageEvent):
    message = await _query_battle_record(event)
    await battle_record.finish(MessageSegment.reply(event.message_id) + message)


@check.handle()
async def _(event: MessageEvent):
    uid = await get_msg_uid(event)
    url = f"https://enka.network/zzz/{uid}"
    #await capture(event, url)


def get_role_name(role):
    role_name = ""
    for item in nickname_json.keys():
        if role in nickname_json.get(item).get("别名", []) or role == item:
            role_name = item
            break
    return role_name


async def get_uid(user_qq):
    qq2uid = load_json(f"{player_info_path}/qq2uid.json")
    return qq2uid.get(str(user_qq), "")


def bind_uid(user_qq, uid):
    qq2uid = load_json(f"{player_info_path}/qq2uid.json")
    qq2uid[str(user_qq)] = uid
    save_json(qq2uid, f"{player_info_path}/qq2uid.json")


def unbind_uid(user_qq):
    qq2uid = load_json(f"{player_info_path}/qq2uid.json")
    qq2uid.pop(str(user_qq))
    save_json(qq2uid, f"{player_info_path}/qq2uid.json")


async def get_msg_uid(event):
    at_user = get_message_at(event.json())
    user_qq = at_user[0] if at_user else event.user_id
    uid = await get_uid(user_qq)
    # uid = genshin_user.uid if genshin_user else None
    if not uid:
        await artifact_list.finish(  # MessageSegment.reply(event.message_id) +
            "请发送'绑定绝区零uidxxxx'后再查询！"
        )
    print(f"UID={uid}")
    return uid


async def get_enka_info(uid, update_info, event):
    update_role_list = []
    if not os.path.exists(f"{player_info_path}/{uid}.json") or update_info:
        status_hint_map = {
        400: "UID 格式错误...",
        404: "玩家不存在（MHY 服务器说的）...",
        424: "查询接口维护中...",
        429: "请求频率限制（被我的或者MHY的服务器）...",
        500: "服务器错误...",
        503: "我搞砸了...",
        }
        req = None
        for url_template in api_url[:2]:
            url = url_template.format(uid)
            try:
                print(f"请求 {url}...")
                req = await client.get(url=url, headers=headers, follow_redirects=True)
            except Exception as e:
                print(f"请求失败: {e}")
                continue
        
            if req.status_code == 200:
                break
            else:
                print(f"状态码异常: {req.status_code}")
        else:
            status_code = req.status_code if req else None
            hint = status_hint_map.get(status_code, "未知问题...")
        
            return await get_card.finish(hint)
        
        data = req.json()
        player_info = PlayerInfo(uid)
        player_info.set_player(data["PlayerInfo"])
        if role_info := data["PlayerInfo"]["ShowcaseDetail"].get("AvatarList", []):
            skipped_roles = []
            for role in role_info:
                role_name, _ = get_name_by_id(str(role["Id"]))
                if not role_name:
                    skipped_roles.append(str(role["Id"]))
                    continue
                try:
                    player_info.set_role(role)
                    update_role_list.append(role_name)
                except Exception as e:
                    await get_card.send(str(e))
            if skipped_roles:
                await get_card.send(
                    f"角色资料暂未收录（ID：{', '.join(skipped_roles)}），已跳过，请更新插件角色资料。"
                )
            if not update_role_list:
                return await get_card.finish("本次没有可更新的角色，请检查角色资料后重试。")
            player_info.save()
        else:
            guide = load_image(f"{other_path}/collections.png")
            guide = image_build(img=guide, quality=100, mode="RGB")
            return await get_card.finish(  # MessageSegment.reply(event.message_id) +
                guide + "在游戏中打开显示详情选项!"
            )
    else:
        player_info = PlayerInfo(uid)
    return player_info, update_role_list


async def check_artifact(event, player_info, roles_list, uid, group_save):
    artifact_all = player_info.data["驱动盘列表"]

    for i in range(6):
        for item in player_info.data["驱动盘列表"][i]:
            if "角色" not in item:
                item["角色"] = ""
            elif item["角色"] in roles_list:
                item["角色"] = ""
        for role_name in roles_list:
            role_data = player_info.get_roles_info(role_name)
            artifact_list = [{} for _ in range(6)]
            if not role_data or "驱动盘" not in role_data:
                continue
            for j in range(len(role_data["驱动盘"])):
                if role_data["驱动盘"][j]:
                    artifact_list[pos_name.index(role_data["驱动盘"][j]["部位"])] = role_data["驱动盘"][j]
            artifact_copy = copy.deepcopy(artifact_list[i])
            if artifact_copy.get("等级", 0) >= 10:
                artifact_copy["角色"] = role_name
                artifact_all[i].append(artifact_copy)
    roles_list = player_info.get_roles_list()
    player_info.data["驱动盘榜单"] = []
    player_info.data["大毕业驱动盘"] = 0
    player_info.data["小毕业驱动盘"] = 0

    for role_name in roles_list:
        role_data = player_info.get_roles_info(role_name)
        try:
            _, _ = await draw_role_card(uid, role_data, player_info, __plugin_version__, only_cal=True)
        except:
            pass
    player_info.save()
    if group_save and isinstance(event, GroupMessageEvent):
        check_group_artifact(event, player_info)


async def check_role_avaliable(role_name, roles_list, event):
    if not roles_list:
        guide = load_image(f"{other_path}/collections.png")
        guide = image_build(img=guide, quality=100, mode="RGB")
        await get_card.finish(  # MessageSegment.reply(event.message_id) +
            guide + "无角色信息,在游戏中将角色放入展柜并输入更新绝区零面板!",
            at_sender=False,
        )
    if role_name not in roles_list:
        await get_card.finish(  # MessageSegment.reply(event.message_id) +
            f"角色展柜里没有{role_name}的信息哦!可查询:{','.join(roles_list)}",
            at_sender=False,
        )


@bind.handle()
async def _(event: MessageEvent, arg: tuple[str, ...] = RegexGroup()):
    msg = arg[0].strip()
    uid = await get_uid(event.user_id)
    if not msg.isdigit():
        await bind.finish(  # MessageSegment.reply(event.message_id) +
            "uid/id必须为纯数字！", at_senders=False
        )
    msg = int(msg)
    if uid:
        await bind.finish(  # MessageSegment.reply(event.message_id) +
            f"您已绑定过uid：{uid}，如果希望更换uid，请先发送绝区零解绑"
        )
    else:
        if 0:#not check_uid(msg):
            await bind.finish(  # MessageSegment.reply(event.message_id) +
                f"绑定的uid{msg}不合法，请重新绑定!"
            )
        bind_uid(event.user_id, msg)
        await bind.finish(  # MessageSegment.reply(event.message_id) +
            f"已成功添加绝区零uid：{msg}"
        )


@unbind.handle()
async def _(event: MessageEvent):
    if get_uid(event.user_id):
        unbind_uid(event.user_id)
        await unbind.send(  # MessageSegment.reply(event.message_id) +
            "用户数据删除成功..."
        )


@import_artifact_hint.handle()
async def _():
    await import_artifact_hint.send(
        "请在PC端按以下步骤操作\n1.下载https://github.com/CRAZYShimakaze/yas/releases/download/0.1.21/yas_artifact_v0.1.21.exe\n2.打开绝区零，切换到背包驱动盘页面，将背包拉到最上面\n3.在该目录下命令行窗口输入./yas_artifact_v0.1.21.exe -f good --min-level 20命令,开始扫描\n4.扫描完成后，添加机器人为好友，将生成的good.json文件私聊发送给机器人即可。"
    )


@artifact_adapt.handle()
# @gold_cost(coin=1, percent=1)
async def test(event: MessageEvent, args: tuple[str, ...] = RegexGroup()):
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


@artifact_recommend.handle()
# @gold_cost(coin=1, percent=1)
async def test(event: MessageEvent, args: tuple[str, ...] = RegexGroup()):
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


@group_artifact_list.handle()
# @gold_cost(coin=1, percent=1)
async def _(event: GroupMessageEvent):
    group_id = event.group_id
    if not os.path.exists(f"{group_info_path}/{group_id}.json"):
        return await group_artifact_list.finish(  # MessageSegment.reply(event.message_id) +
            "未收录任何驱动盘信息,请先进行查询!"
        )
    else:
        group_artifact_info = load_json(f"{group_info_path}/{group_id}.json")
        img, _ = await draw_artifact_card(
            "群驱动盘榜单",
            group_id,
            group_artifact_info,
            None,
            None,
            __plugin_version__,
            1,
        )
        return await group_artifact_list.send(  # MessageSegment.reply(event.message_id) +
            img
        )


@artifact_list.handle()
# @gold_cost(coin=1, percent=1)
async def _(event: MessageEvent):
    uid = await get_msg_uid(event)
    if not os.path.exists(f"{player_info_path}/{uid}.json"):
        return await artifact_list.finish(  # MessageSegment.reply(event.message_id) +
            "未收录任何角色信息,请先进行角色查询!", at_sender=False
        )
    else:
        player_info = PlayerInfo(uid)
        if not player_info.data["驱动盘榜单"]:
            return await artifact_list.finish(  # MessageSegment.reply(event.message_id) +
                "未收录任何驱动盘信息,请先输入'更新面板'命令!", at_sender=False
            )
        roles_list = player_info.get_roles_list()
        img, text = await draw_artifact_card(
            "驱动盘榜单",
            uid,
            player_info.data["驱动盘榜单"],
            player_info.data["大毕业驱动盘"],
            player_info.data["小毕业驱动盘"],
            __plugin_version__,
        )
        return await artifact_list.send(  # MessageSegment.reply(event.message_id) +
            img + text, at_sender=False
        )  # + f"\n数据来源:{','.join(roles_list)}", at_sender=True)


@get_card.handle()
async def _(event: MessageEvent, args: tuple[str, ...] = RegexGroup()):
    role = args[0].strip()
    at_user = args[1].strip()
    merge_ = role + at_user
    # if role not in ["更新绝区零", "刷新绝区零"]:
    if "绝区零" not in merge_ and "zzz" not in merge_:
        role = get_role_name(role)
    if not role:
        return
    if at_user.isdigit():
        uid = int(at_user)
    else:
        uid = await get_msg_uid(event)
    if ("更新" in merge_ or "刷新" in merge_) and ("绝区零" in merge_ or "zzz" in merge_):
        if at_user:
            await update(event, uid, group_save=False)
        else:
            await update(event, uid, group_save=True)
    else:
        await gen(event, uid, role, at_user=at_user)


@group_best.handle()
async def _(event: GroupMessageEvent, args: tuple[str, ...] = RegexGroup()):
    role = args[1].strip()
    role = get_role_name(role)
    if not role:
        return
    role_path = f"{group_info_path}/{event.group_id}/{role}"
    if not os.path.exists(role_path):
        await group_best.finish(  # MessageSegment.reply(event.message_id) +
            f"本群还没有{role}的数据收录哦！赶快去查询吧！", at_sender=False
        )
    else:
        data = sorted(os.listdir(role_path), key=lambda x: float(x.split("-")[0]))
        role_info = data[-1]
        role_pic = load_image(f"{role_path}/{role_info}")
        role_pic = image_build(img=role_pic, quality=100, mode="RGB")
        bot = nonebot.get_bot()
        try:
            qq_name = await bot.get_group_member_info(
                group_id=event.group_id,
                user_id=int(role_info.split("-")[-1].rstrip(".png")),
            )
            qq_name = qq_name["card"] or qq_name["nickname"]
        except:
            qq_name = await bot.get_stranger_info(user_id=int(role_info.split("-")[-1].rstrip(".png")))
            qq_name = qq_name["nickname"]
        await group_best.finish(  # MessageSegment.reply(event.message_id) +
            f"本群最强{role}!仅根据驱动盘评分评判.\n由'{qq_name}'查询\n" + role_pic
        )


@group_worst.handle()
async def _(event: GroupMessageEvent, args: tuple[str, ...] = RegexGroup()):
    role = args[1].strip()
    role = get_role_name(role)
    if not role:
        return
    role_path = f"{group_info_path}/{event.group_id}/{role}"
    if not os.path.exists(role_path) or len(os.listdir(role_path)) < 2:
        await group_worst.finish(  # MessageSegment.reply(event.message_id) +
            f"本群还没有最菜{role}的数据收录哦！赶快去查询吧！", at_sender=False
        )
    else:
        data = sorted(os.listdir(role_path), key=lambda x: float(x.split("-")[0]))
        role_info = data[0]
        role_pic = load_image(f"{role_path}/{role_info}")
        role_pic = image_build(img=role_pic, quality=100, mode="RGB")
        bot = nonebot.get_bot()
        try:
            qq_name = await bot.get_group_member_info(
                group_id=event.group_id,
                user_id=int(role_info.split("-")[-1].rstrip(".png")),
            )
            qq_name = qq_name["card"] or qq_name["nickname"]
        except:
            qq_name = await bot.get_stranger_info(user_id=int(role_info.split("-")[-1].rstrip(".png")))
            qq_name = qq_name["nickname"]
        await group_worst.finish(  # MessageSegment.reply(event.message_id) +
            f"本群最菜{role}!仅根据驱动盘评分评判.\n由'{qq_name}'查询\n" + role_pic
        )


@reset_best.handle()
async def _(event: GroupMessageEvent, arg: Message = CommandArg()):
    role = arg.extract_plain_text().strip()
    role = get_role_name(role)
    if not role:
        return
    role_path = f"{group_info_path}/{event.group_id}/{role}"
    shutil.rmtree(role_path, ignore_errors=True)
    await reset_best.finish(f"重置群{role}成功!")


@card_list.handle()
async def _(event: MessageEvent, arg: Message = CommandArg()):
    msg = arg.extract_plain_text().strip().split()
    if msg:
        return
    uid = await get_msg_uid(event)
    await get_char(uid, event)


@role_rank.handle()
# @gold_cost(coin=1, percent=1)
async def _(
    bot: Bot,
    event: GroupMessageEvent,
    args: tuple[str, ...] = RegexGroup(),
):
    role_name = get_role_name(args[0].strip())
    if not role_name:
        return await role_rank.finish()
    try:
        members = await bot.get_group_member_list(group_id=event.group_id)
    except Exception:
        return await role_rank.finish("获取群成员列表失败，请稍后重试。", at_sender=False)

    try:
        uid_map = load_json(f"{player_info_path}/qq2uid.json")
    except (OSError, UnicodeError, ValueError):
        uid_map = {}
    entries = collect_role_rank_entries(
        members or [],
        uid_map,
        player_info_path,
        role_name,
    )
    if not entries:
        return await role_rank.finish(
            f"本群暂无可用于{role_name}评分排行的数据，请群成员先绑定 UID 并更新绝区零面板。",
            at_sender=False,
        )

    image = await draw_role_rank_card(
        f"{role_name}评分排行",
        role_name,
        event.group_id,
        entries,
        __plugin_version__,
    )
    await role_rank.send(image_build(image, quality=100), at_sender=False)


async def get_char(uid, event):
    url = enka_url.format(uid)
    if not os.path.exists(f"{player_info_path}/{uid}.json"):
        try:
            req = await client.get(url=url, follow_redirects=True)
        except Exception as e:
            print(e)
            return await get_card.finish("更新出错,请重试...")
        if req.status_code != 200:
            return await get_card.finish("服务器维护中,请稍后再试...")
        data = req.json()
        player_info = PlayerInfo(uid)
        try:
            player_info.set_player(data["playerInfo"])
            if data.get("avatarInfoList", ""):
                for role in data["avatarInfoList"]:
                    player_info.set_role(role)
                player_info.save()
            else:
                guide = load_image(f"{other_path}/collections.png")
                guide = image_build(img=guide, quality=100, mode="RGB")
                await get_card.finish(  # MessageSegment.reply(event.message_id) +
                    guide + "在游戏中打开显示详情选项!", at_sender=False
                )
        except Exception as e:
            print(e)
            return  # await char_card.finish("发生错误，请尝试更新命令！", at_sender=True)
    else:
        player_info = PlayerInfo(uid)
    roles_list = player_info.get_roles_list()
    if not roles_list:
        guide = load_image(f"{other_path}/collections.png")
        guide = image_build(img=guide, quality=100, mode="RGB")
        await get_card.finish(  # MessageSegment.reply(event.message_id) +
            guide + "无角色信息,在游戏中将角色放入展柜并输入更新角色卡XXXX(uid)!",
            at_sender=False,
        )
    else:
        await card_list.send(  # MessageSegment.reply(event.message_id) +
            await draw_role_pic(uid, roles_list, player_info), at_sender=False
        )


# @driver.on_startup
# @gold_cost(coin=1, percent=1)
async def gen(event, uid, role_name, at_user=0):
    player_info, _ = await get_enka_info(uid, update_info=False, event=event)
    roles_list = player_info.get_roles_list()
    await check_role_avaliable(role_name, roles_list, event)
    role_data = player_info.get_roles_info(role_name)
    panel_ranks = await get_panel_ranks(player_info_path, uid, role_name, role_data)
    img, score = await draw_role_card(
        uid, role_data, player_info, __plugin_version__, only_cal=False, panel_ranks=panel_ranks
    )
    msg = "" if at_user else check_role(role_name, event, img, score)
    img = image_build(img=img, quality=100, mode="RGB")
    await get_card.send(  # MessageSegment.reply(event.message_id) +
        msg + img, at_sender=False
    )


# @driver.on_startup
# @gold_cost(coin=1, percent=1)
async def update(event, uid, group_save):
    if os.path.exists(f"{player_info_path}/{uid}.json"):
        data = load_json(f"{player_info_path}/{uid}.json")
        if "玩家信息" in data.keys():
            given_time_str = data["玩家信息"]["更新时间"]
            given_time = datetime.strptime(given_time_str, "%Y-%m-%d %H:%M:%S")

            # 获取当前时间的datetime对象
            current_time = datetime.now()

            # 计算时间差并转换为秒数
            time_difference_seconds = (current_time - given_time).total_seconds()
            mod_time = os.path.getmtime(f"{player_info_path}/{uid}.json")
            cd_time = int(time.time() - mod_time)
            if time_difference_seconds < 60:
                await get_card.finish(  # MessageSegment.reply(event.message_id) +
                    f"{60 - cd_time}秒后可再次更新!", at_sender=False
                )
    player_info, update_role_list = await get_enka_info(uid, update_info=True, event=event)
    await check_artifact(event, player_info, update_role_list, uid, group_save)
    await get_card.send(  # MessageSegment.reply(event.message_id) +
        await draw_role_pic(uid, update_role_list, player_info)
    )


def check_role(role_name, event, img, score):
    if isinstance(event, GroupMessageEvent) and str(score)[-1] != "*":
        role_path = f"{group_info_path}/{event.group_id}/{role_name}/{score}-{event.user_id}.png"
        role_path = Path(role_path)
        role_path.parent.mkdir(parents=True, exist_ok=True)
        if not os.listdir(role_path.parent):
            img.save(role_path)
            return f"恭喜成为本群最强{role_name}!\n"
        else:
            data = sorted(os.listdir(role_path.parent), key=lambda x: float(x.split("-")[0]))
            role_info_best = data[-1].split("-")
            if len(os.listdir(role_path.parent)) == 1:
                img.save(role_path)
                if float(role_info_best[0]) <= score:
                    old_best = int(role_info_best[1].rstrip(".png"))
                    if old_best != event.user_id:
                        return Message(f"恭喜你击败{MessageSegment.at(old_best)}成为本群最强{role_name}!\n")
                    else:
                        return f"你仍然是本群最强{role_name}!\n"
                else:
                    return f"恭喜你成为本群最菜{role_name}!\n"
            else:
                if float(role_info_best[0]) <= score:
                    os.unlink(f"{role_path.parent}/{data[-1]}")
                    img.save(role_path)
                    old_best = int(role_info_best[1].rstrip(".png"))
                    if old_best != event.user_id:
                        return Message(f"恭喜你击败{MessageSegment.at(old_best)}成为本群最强{role_name}!\n")
                    else:
                        return f"你仍然是本群最强{role_name}!\n"
                else:
                    role_info_worst = data[0].split("-")
                    if float(role_info_worst[0]) >= score:
                        os.unlink(f"{role_path.parent}/{data[0]}")
                        img.save(role_path)
                        old_worst = int(role_info_worst[1].rstrip(".png"))
                        if old_worst != event.user_id:
                            return Message(f"恭喜你帮助{MessageSegment.at(old_worst)}摆脱最菜{role_name}的头衔!\n")
                        else:
                            return f"你仍然是本群最菜{role_name}!\n"
                    else:
                        return ""
    return ""


def check_group_artifact(event, player_info):
    if not os.path.exists(f"{group_info_path}/{event.group_id}.json"):
        group_artifact_info = []
    else:
        group_artifact_info = load_json(f"{group_info_path}/{event.group_id}.json")
    group_player_info = copy.deepcopy(player_info.data["驱动盘榜单"])
    for item in group_player_info:
        item["QQ"] = event.user_id
        if item not in group_artifact_info:
            group_artifact_info.append(item)
    group_artifact_info_20 = sorted(group_artifact_info, key=lambda x: float(x["评分"]), reverse=True)[:20]
    save_json(group_artifact_info_20, f"{group_info_path}/{event.group_id}.json")


def check_uid(uid):
    return re.search(r"^[123456789]\d{7}$", str(uid)) is not None


async def get_update_info():
    url = "https://raw.githubusercontent.com/CRAZYShimakaze/zhenxun_plugin_zenlesszonezero_role_info/main/README.md"
    try:
        version = await client.get(url, follow_redirects=True)
        version = re.search(
            r"\*\*\[v[0-9]+(?:\.[0-9]+)*\]((?:.|\n)*?)\*\*",
            str(version.text),
        )
    except Exception as e:
        print(f"{__zx_plugin_name__}插件获取更新内容失败，请检查github连接性是否良好!: {e}")
        return ""
    if not version:
        return ""
    return version.group(1).strip()


async def _get_update_message():
    url = "https://raw.githubusercontent.com/CRAZYShimakaze/zhenxun_plugin_zenlesszonezero_role_info/main/__init__.py"
    try:
        version = await client.get(url, follow_redirects=True)
        version = re.search(
            r'version\s*=\s*"([0-9]+(?:\.[0-9]+)*)"',
            str(version.text),
        )
    except Exception as e:
        print(f"{__zx_plugin_name__}插件检查更新失败，请检查github连接性是否良好!: {e}")
        return None
    if not version:
        print(f"{__zx_plugin_name__}插件检查更新失败，远端版本号格式无效")
        return None
    latest_version = version.group(1)
    if _version_key(latest_version) <= _version_key(__plugin_version__):
        return None
    update_info = await get_update_info()
    return f"检测到{__zx_plugin_name__}插件有更新(当前V{__plugin_version__},最新V{latest_version})！请前往github下载！\n本次更新内容如下:\n{update_info}"


async def _notify_update_to_superusers():
    message = await _get_update_message()
    if not message:
        return
    bot = nonebot.get_bot()
    for admin in bot.config.superusers:
        await bot.send_private_msg(user_id=int(admin), message=message)


@check_update.handle()
async def _check_update():
    message = await _get_update_message()
    if message:
        await check_update.send(message)


@driver.on_startup
async def _():
    scheduler.add_job(
        _notify_update_to_superusers,
        "cron",
        hour=random.randint(9, 22),
        minute=random.randint(0, 59),
        id="zenlesszonezero_role_info",
    )
