"""Render an illustrative dashboard with synthetic data against a local server."""
from pathlib import Path
from time import time
from playwright.sync_api import sync_playwright

now = time()
names = ["Compiler", "Editor", "Web browser", "Simulator", "Background tasks"]
metrics = dict(cores=10, load=5.2, cpu=64, ram=11.3, total=16, swap=2.4, gpu=28,
               pressure="normal", system=52, disk=174, at=now, blockers=[],
               processes=[dict(name=name, count=i+1, cpu=round(273/(i+1)**2, 1),
                               mb=2210-i*310) for i, name in enumerate(names)],
               active=[dict(name="Coast · Graphics", cpu=273, mb=2210, count=5)],
               helpers=[dict(name="node", count=6, quiet=4, adopted=False)],
               history=[[x, 10+x%23, 8+x/20, 2+x/160] for x in
                        [15, 22, 34, 28, 42, 31, 22, 38, 55, 44, 51, 70, 62, 83, 69, 64]])
jobs = [dict(project=project, label=label, agent=agent, status=status,
             submitted=now-250, started=start, ended=end)
        for project, label, agent, status, start, end in [
            ("Coast", "WebGL player", "Graphics", "running", now-152, None),
            ("Orbit", "iOS tests", "Mobile", "queued", None, None),
            ("Coast", "Release archive", "Release", "held", None, None),
            ("Orbit", "Debug build", "Mobile", "succeeded", now-410, now-290)]]

with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page(viewport={"width": 1280, "height": 950})
    page.route("**/api", lambda r: r.fulfill(json=dict(metrics=metrics, jobs=jobs, paused=False, now=now)))
    page.goto("http://127.0.0.1:8976/")
    page.get_by_text("WebGL player", exact=False).wait_for()
    page.screenshot(path=str(Path(__file__).with_name("preview.png")), full_page=True)
    browser.close()
