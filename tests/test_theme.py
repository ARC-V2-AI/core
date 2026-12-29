from arc.theme import ARC_CORE_QT_STYLESHEET, ARC_CORE_RICH_THEME, FORGE_DARK


def test_core_rich_theme_exposes_forge_semantic_styles():
    expected = {
        "arc.brand",
        "arc.info",
        "arc.success",
        "arc.warning",
        "arc.error",
        "arc.table.header",
        "arc.log.debug",
        "arc.log.info",
        "arc.log.warning",
        "arc.log.error",
        "arc.log.critical",
    }

    assert expected <= ARC_CORE_RICH_THEME.styles.keys()


def test_forge_palette_uses_the_shared_brand_accent():
    assert FORGE_DARK["accent"] == "#D99A66"
    assert FORGE_DARK["success"] == "#A7C6A7"
    assert FORGE_DARK["warning"] == "#E3C17B"
    assert FORGE_DARK["error"] == "#E4A096"
    assert FORGE_DARK["info"] == "#9DBBD0"


def test_core_tray_stylesheet_uses_forge_surfaces_and_accent():
    assert FORGE_DARK["canvas"] in ARC_CORE_QT_STYLESHEET
    assert FORGE_DARK["surface"] in ARC_CORE_QT_STYLESHEET
    assert FORGE_DARK["accent"] in ARC_CORE_QT_STYLESHEET
