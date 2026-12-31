from ui import themes


def qss_hud_metal_header_feel() -> str:
    return themes.get_current()["qss"]


def qss_white_results() -> str:
    # Lấy phần result zone từ qss hiện tại (dùng chung)
    return ""
