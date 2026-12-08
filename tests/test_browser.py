import os

import pytest

from executors import DockerSandboxExecutor


@pytest.mark.skipif(not os.getenv("WIZCODER_BROWSER_TEST"), reason="browser runner image required")
def test_chromium_loads_a_local_page_offline():
    runner = DockerSandboxExecutor(image=os.environ["WIZCODER_BROWSER_TEST"], timeout=90)
    checks = """
from selenium import webdriver
from selenium.webdriver.chrome.service import Service


def test_browser():
    options = webdriver.ChromeOptions()
    options.binary_location = "/usr/bin/chromium"
    for option in ("--headless", "--no-sandbox", "--disable-dev-shm-usage"):
        options.add_argument(option)
    with webdriver.Chrome(service=Service("/usr/bin/chromedriver"), options=options) as driver:
        driver.get("data:text/html,<title>WizCoder fixture</title>")
        assert driver.title == "WizCoder fixture"
"""
    result = runner.execute("# Browser smoke fixture\n", checks)
    assert result["is_passed"], result["execution_logs"]
