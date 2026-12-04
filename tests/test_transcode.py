from lucidadl.transcode import build_cmd


def test_build_cmd_aac_default_encoder():
    cmd = build_cmd("ffmpeg", "in.flac", "out.m4a", "m4a", "256k")
    assert cmd[0] == "ffmpeg"
    assert "-c:a" in cmd
    i = cmd.index("-c:a")
    assert cmd[i + 1] == "aac"
    assert cmd[cmd.index("-b:a") + 1] == "256k"
    assert cmd[-1] == "out.m4a"


def test_build_cmd_aac_libfdk_encoder():
    cmd = build_cmd("ffmpeg", "in.flac", "out.m4a", "m4a", "256k", aac_encoder="libfdk_aac")
    i = cmd.index("-c:a")
    assert cmd[i + 1] == "libfdk_aac"
    assert cmd[cmd.index("-b:a") + 1] == "256k"


def test_build_cmd_aac_format_alias():
    cmd = build_cmd("ffmpeg", "in.flac", "out.aac", "aac", None, aac_encoder="libfdk_aac")
    i = cmd.index("-c:a")
    assert cmd[i + 1] == "libfdk_aac"
    # default bitrate preserved
    assert cmd[cmd.index("-b:a") + 1] == "256k"
