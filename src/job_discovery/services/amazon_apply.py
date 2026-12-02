"""Apply to Amazon India SDE roles using an authorized Amazon Jobs session."""

import argparse
import json
import os
import re
from pathlib import Path
from urllib.parse import urlencode, urlparse

from playwright.sync_api import Page, TimeoutError, sync_playwright

BASE = "https://www.amazon.jobs"
APPLICATIONS_URL = f"{BASE}/en-US/applicant"
TARGET = 20
TITLE = re.compile(r"\b(?:SDE|software dev(?:elopment)? engineer)\b", re.I)
ANSWERS = {
    "total non-internship professional software development experience": "more than 5 years",
    "total non-internship design or architecture": "more than 4 years",
    "experience programming with at least one": "Yes",
    "highest level of education": "Bachelor's degree or equivalent",
    "bachelor's degree in computer science": "Yes",
}
ELIGIBILITY = {
    "HAVE_YOU_PREVIOUSLY_APPLIED_TO_AMAZON_OR_ANY_AMAZON_SUBSIDIARY_OR_AFFILIATE": "YES",
    "PREVIOUS_AMAZON_EMPLOYMENT": "NO",
    "NON_COMPETITION_AGREEMENT_STATUS": "NO",
    "REQUIRE_SPONSORSHIP_IND": "NO",
    "GEF_EXT_GOVERNMENT_EMPLOYEE": "NEVER",
    "DEEMED_EXPORT_DO_YOU_CURRENTLY_RESIDE_IN": "NO",
    "DEEMED_EXPORT_PERMANENT_RESIDENT_OTHER_COUNTRY_FIRST_V2": "NO",
}


def discover(page: Page):
    seen = set()
    for query in ("Software Development Engineer", "Software Dev Engineer", "SDE"):
        for offset in range(0, 500, 10):
            params = urlencode(
                {
                    "base_query": query,
                    "country": "IND",
                    "loc_query": "India",
                    "offset": offset,
                    "result_limit": 10,
                }
            )
            page.goto(f"{BASE}/en/search?{params}", wait_until="domcontentloaded")
            job_links = page.locator('a[href*="/en/jobs/"]')
            try:
                job_links.first.wait_for(state="attached", timeout=10000)
            except TimeoutError:
                break
            links = job_links.evaluate_all(
                "(links) => links.map(a => [a.href, a.textContent.trim()])"
            )
            if not links:
                break
            for url, title in links:
                match = re.match(r"/en/jobs/(\d+)(?:/|$)", urlparse(url).path)
                if match and TITLE.search(title):
                    job_id = match[1]
                    if job_id not in seen:
                        seen.add(job_id)
                        yield job_id, url
            if len({url for url, _ in links}) < 10:
                break


def advance(panel):
    panel.get_by_role("button", name="Continue", exact=True).evaluate("b => b.click()")


def apply(page: Page, job_id: str, url: str, dry_run: bool) -> str:
    page.goto(url, wait_until="domcontentloaded")
    link = page.get_by_role("link", name=re.compile("^Apply now"))
    destination = link.get_attribute("href", timeout=5000)
    expected = f"{BASE}/applicant/jobs/{job_id}/apply"
    if destination != expected:
        return "unrecognized_application_destination"
    if dry_run:
        return "discovered"
    page.goto(expected, wait_until="domcontentloaded")
    tabs = page.get_by_role("tablist", name="My progress")
    tabs.wait_for(timeout=10000)
    if not tabs.get_by_role("tab", name=re.compile("completed.*Contact information")).count():
        return "contact_profile_required"
    skip = page.get_by_role("link", name="Skip & continue", exact=True)
    if skip.is_visible():
        skip.evaluate("b => b.click()")
    questions = tabs.get_by_role("tab", name=re.compile("Job-specific questions"))
    if questions.is_enabled():
        questions.evaluate("b => b.click()")
    panel = page.get_by_role("tabpanel", name="Job-specific questions")
    panel.wait_for(timeout=5000)
    for field in panel.locator("select:visible").all():
        prompt = field.evaluate(
            """e => {
                let p = e.parentElement;
                while (p && p.querySelectorAll('select').length === 1) {
                    const label = p.querySelector('label, legend');
                    if (label?.innerText.trim()) return label.innerText.trim();
                    p = p.parentElement;
                }
                return e.getAttribute('aria-label') || '';
            }"""
        ).lower()
        answer = next((value for key, value in ANSWERS.items() if key in prompt), None)
        if answer:
            field.select_option(label=answer, timeout=3000)
        elif "total full software development life cycle" not in prompt:
            return "unverified_job_question"
    advance(panel)
    panel = page.get_by_role("tabpanel", name="Work Eligibility")
    panel.wait_for(timeout=5000)
    names = set(panel.locator("input[type=radio]").evaluate_all("xs => xs.map(x => x.name)"))
    if names != ELIGIBILITY.keys():
        return "unverified_eligibility_question"
    for name, value in ELIGIBILITY.items():
        panel.locator(f'input[name="{name}"][value="{value}"]').evaluate(
            "e => { if (!e.checked) e.click(); }"
        )
    citizenship = panel.locator("select").filter(has=page.locator("option[value=INDIA]"))
    citizenship.select_option("INDIA", timeout=3000)
    advance(panel)
    submit = page.get_by_role("button", name="Submit application", exact=True)
    submit.wait_for(timeout=5000)
    if f"/jobs/{job_id}/apply" not in urlparse(page.url).path:
        return "unexpected_review_page"
    submit.evaluate("b => { if (!b.disabled) b.click(); }")
    page.wait_for_url(f"**/{job_id}/summary?result=success", timeout=15000)
    if "has been submitted" in page.locator("main").inner_text(timeout=5000):
        return "submitted"
    return "unverified_submission"


def capture_session(output: Path) -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()
        page.goto(APPLICATIONS_URL, wait_until="domcontentloaded")
        print(
            "Sign in to Amazon Jobs. Capture will save when the application dashboard opens.",
            flush=True,
        )
        page.wait_for_url(
            re.compile(r"^https://www\.amazon\.jobs/(?:[\w-]+/)?applicant/?(?:[?#].*)?$"),
            timeout=600000,
        )
        page.get_by_text("Software Development Engineer 2", exact=False).first.wait_for(
            timeout=120000
        )
        state = context.storage_state()

        def is_amazon_jobs(host: str) -> bool:
            return host == "amazon.jobs" or host.endswith(".amazon.jobs")

        state["cookies"] = [
            cookie for cookie in state["cookies"] if is_amazon_jobs(cookie["domain"].lstrip("."))
        ]
        state["origins"] = [
            origin
            for origin in state["origins"]
            if is_amazon_jobs(urlparse(origin["origin"]).hostname or "")
        ]
        if not state["cookies"]:
            raise RuntimeError("No Amazon Jobs session cookies found.")
        with os.fdopen(os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
            json.dump(state, handle)
        print("Amazon Jobs session captured.", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--storage-state", type=Path)
    parser.add_argument("--report", type=Path, default=Path("amazon-applications.json"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--capture-session", type=Path)
    parser.add_argument("--profile-dir", type=Path)
    parser.add_argument("--sign-in", action="store_true")
    args = parser.parse_args()
    if args.capture_session:
        capture_session(args.capture_session)
        return
    if args.sign_in and not args.profile_dir:
        parser.error("--sign-in requires --profile-dir")
    if args.profile_dir and args.storage_state:
        parser.error("Use either --profile-dir or --storage-state")
    if not args.dry_run and not (args.storage_state or args.profile_dir):
        parser.error("Live submissions require --storage-state or --profile-dir")
    results = []
    submitted = 0
    with sync_playwright() as playwright:
        if args.profile_dir:
            args.profile_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            context = playwright.chromium.launch_persistent_context(
                args.profile_dir, channel="chrome", headless=False
            )
        else:
            browser = playwright.chromium.launch()
            context = browser.new_context(storage_state=args.storage_state)
        search_page, application_page = context.new_page(), context.new_page()
        if args.sign_in:
            application_page.goto(APPLICATIONS_URL, wait_until="domcontentloaded")
            print("Sign in to Amazon Jobs in Chrome. Waiting for My applications.", flush=True)
            application_page.get_by_text(
                "Software Development Engineer 2", exact=False
            ).first.wait_for(timeout=600000)
            context.close()
            print("Amazon Jobs sign-in verified.", flush=True)
            return
        if not args.dry_run:
            application_page.goto(APPLICATIONS_URL, wait_until="domcontentloaded")
            try:
                application_page.get_by_text(
                    "Software Development Engineer 2", exact=False
                ).first.wait_for(timeout=15000)
            except TimeoutError:
                host = urlparse(application_page.url).hostname
                raise RuntimeError(
                    f"Amazon applicant session not verified (host: {host})."
                ) from None
        for job_id, url in discover(search_page):
            try:
                status = apply(application_page, job_id, url, args.dry_run)
            except Exception as exc:
                status = f"unverified_{type(exc).__name__}"
            results.append({"job_id": job_id, "url": url, "status": status})
            submitted += status == "submitted"
            if submitted >= TARGET or (args.dry_run and len(results) >= TARGET):
                break
        context.close()
    args.report.write_text(
        json.dumps(
            {
                "target": TARGET,
                "submitted": submitted,
                "dry_run": args.dry_run,
                "shortfall": None if args.dry_run else TARGET - submitted,
                "results": results,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    if not results:
        raise RuntimeError("Amazon search returned no readable listings.")
    if not args.dry_run and submitted < TARGET:
        print(f"::warning::Amazon submissions: {submitted}/{TARGET}. See the report.")


if __name__ == "__main__":
    main()
