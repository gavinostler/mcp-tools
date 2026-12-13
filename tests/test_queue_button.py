import sys

import pytest

if sys.platform != "win32":
    pytest.skip("studio_import is Windows only", allow_module_level=True)

from PIL import Image, ImageDraw

from mcp_tools.studio_import import button_in

BLUE, DARK = (51, 95, 255), (30, 31, 34)


def test_finds_the_button_not_outlines_or_links():
    im = Image.new("RGB", (1000, 160), DARK)
    d = ImageDraw.Draw(im)
    d.rectangle((100, 40, 800, 80), outline=BLUE)  # a focused search box: long but 1 px tall
    d.rectangle((850, 45, 960, 75), fill=BLUE)  # the Import button
    d.rectangle((100, 120, 400, 125), fill=BLUE)  # blue link text: wide but short
    assert button_in(im) == (905, 51)


def test_none_while_greyed_out():
    im = Image.new("RGB", (1000, 160), DARK)
    ImageDraw.Draw(im).rectangle((850, 45, 960, 75), fill=(90, 90, 90))
    assert button_in(im) is None
