import os
from unittest.mock import Mock

import pytest

from agent import CodeGenerationOutput
from main import main


@pytest.mark.skipif(not os.getenv("WIZCODER_BROWSER_TEST"), reason="browser runner image required")
def test_browser_renders_chart_with_preinstalled_dependencies(tmp_path, monkeypatch):
    checks = """
from pathlib import Path
from matplotlib import pyplot as plt
from selenium import webdriver
from selenium.webdriver.chrome.service import Service


def test_browser():
    options = webdriver.ChromeOptions()
    options.binary_location = "/usr/bin/chromium"
    for option in ("--headless", "--no-sandbox", "--disable-dev-shm-usage"):
        options.add_argument(option)
    with webdriver.Chrome(service=Service("/usr/bin/chromedriver"), options=options) as driver:
        driver.get("data:text/html,<title>Price fixture</title><p id='prices'>10 20</p>")
        first, second = map(int, driver.find_element("id", "prices").text.split())
    fig, ax = plt.subplots()
    ax.bar(["First", "Second"], [first, second])
    fig.savefig("prices.png")
    plt.close(fig)
    assert Path("prices.png").is_file()
"""
    model = Mock()
    model.with_structured_output.return_value.stream.return_value = iter([
        CodeGenerationOutput(reasoning="browser fixture", code="# Chart fixture", test_code=checks,
                             requirements="selenium\nmatplotlib\n"),
    ])
    monkeypatch.setattr("agent.get_llm", lambda: model)
    monkeypatch.setenv("WIZCODER_MAX_ITERATIONS", "1")
    bundle = tmp_path / "run"
    image = os.environ["WIZCODER_BROWSER_TEST"]
    runner = [] if image == "wizcoder-browser:latest" else ["--runner-image", image]
    assert main([
        "--executor", "docker", "--offline-dependencies", *runner,
        "--bundle", str(bundle), "--artifact", "prices.png", "--output", str(tmp_path / "solution.py"),
        "Render sample prices from a local browser page",
    ]) == 0
    assert (bundle / "artifacts/prices.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
