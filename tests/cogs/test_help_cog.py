from cogs import help_info


def test_help_command_registered():
    assert help_info.HelpCog.help_cmd.name == "help"


def test_help_embed_covers_every_module_section():
    embed = help_info.build_help_embed()
    names = [f.name for f in embed.fields]
    for keyword in ("報價", "盤中監控", "盤後日報", "AI 股評", "選股", "籌碼排行", "夜間策略掃描", "晨間美股/夜盤簡報"):
        assert any(keyword in n for n in names), f"缺 {keyword} 區塊"


def test_help_embed_explains_channel_binding_and_fits_limits():
    embed = help_info.build_help_embed()
    assert "在哪個頻道輸入指令" in embed.description
    for f in embed.fields:
        assert len(f.value) <= 1024  # Discord Embed field 上限
