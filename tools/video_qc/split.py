from __future__ import annotations

import base64
import json

import cv2


def ask_split(engine, image, has_ref):
    data = base64.b64encode(
        cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 94])[1]
    ).decode()
    state = (
        ("左上角为目标上衣商品图，不是视频。其余五格为" if has_ref else "六格为")
        + "同一视频的不同时间，按从左到右、从上到下排列。每格单独检查，一个明显错误就算有问题。"
    )

    def choice(ins, a, b):
        return {"type": "choice", "instructions": ins, "criteria": {"bad": a, "ok": b}}

    questions = {
        "style": choice(
            "只看上衣，逐格对比第一格的领口和前襟、袖长。特别留意套头圆领出现纵向纽扣或开衫深V。忽略裤装、褶皱和姿势。",
            "出现明显不同的领型、门襟、袖长或款式",
            "可见结构与第一格一致或被自然遮挡",
        ),
        "color": choice(
            "只对比每格上衣主色和大图案。注意背面、特写或转身突然换成灰色衬衣。允许阴影、轻微模糊和小字变形。",
            "任一格出现明显变色、换图案或换衣",
            "同款同色，主要图案合理",
        ),
        "body": choice(
            "仅检查视频人物。每格分别沿肩膀数到指尖。举手机的手也算一只，查第三条臂、粘连、穿透、悬空手和重复人脸。",
            "至少一处明显多肢、畸形或不自然融合",
            "各格人体均合理，正常遮挡",
        ),
        "ghost": choice(
            "逐格查找半透明衣摆、肢体残影、衣纹错位、背景破碎、大片涂抹或异常闪屏。",
            "有明显合成破绽",
            "图像自然完整",
        ),
    }
    q = {
        "state": state,
        "images": ["data:image/jpeg;base64," + data],
        "questions": questions,
    }
    engine.p.stdin.write((json.dumps(q, ensure_ascii=False) + "\n").encode())
    engine.p.stdin.flush()
    a = engine.receive()["answers"]
    return {k: round(float(a[k]["probabilities"]["bad"]), 6) for k in questions}
