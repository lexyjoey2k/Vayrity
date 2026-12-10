"""Run against the local Vite server with Python Playwright, Chromium and pdftotext."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

URL = os.environ.get("VAYRITY_TEST_URL", "http://127.0.0.1:5173/")
KEY = "vayrity_app_data_v14"


def category(id_, amount, name=None, kind="essential", **extra):
    return dict(id=id_, name=name or id_, amount=amount, type=kind, **extra)


def debt(id_, balance, interest, minimum):
    return dict(id=id_, name=id_, balance=balance, interest=interest, minPayment=minimum)


class Suite:
    def __init__(self, context):
        self.context = context
        host = urlsplit(URL).netloc
        context.route("**/*", lambda request: (
            request.continue_() if urlsplit(request.request.url).netloc == host else request.abort()
        ))
        self.page = context.new_page()
        self.page.set_default_timeout(3500)

    def button(self, name):
        return self.page.get_by_role("button", name=name, exact=True)

    def click(self, name):
        self.button(name).click()

    def text(self):
        return self.page.locator("body").inner_text()

    def see(self, *text):
        body = self.text().casefold()
        for item in text:
            assert item.casefold() in body, item

    def storage(self):
        return self.page.evaluate("(key) => JSON.parse(localStorage.getItem(key))", KEY)

    def start(self, saved=None, key=KEY):
        self.page.goto(URL)
        self.page.evaluate(
            "([key,saved]) => { localStorage.clear(); if (saved) localStorage.setItem(key, JSON.stringify(saved)); }",
            [key, saved],
        )
        self.page.reload()

    def full(self, saved=None, key=KEY):
        self.start(saved, key)
        self.click("Use full setup instead")
        self.click("Continue")

    def result(self):
        self.click("Continue")
        self.click("Continue")
        self.click("Review Details")
        self.click("Generate My Plan")

    def input(self, label):
        return self.page.get_by_role("textbox", name=label, exact=True)

    def fields(self):
        return self.page.locator("input[inputmode]:visible")

    def base(self, **updates):
        return dict(income=2500, bills=[dict(id="rent", name="Rent", amount=900)],
                    budgetCategories=[category("Groceries", 600)], **updates)

    def quick(self):
        self.start()
        self.click("Start Quick Plan")
        self.input("Income amount (monthly)").fill("2500")
        self.click("Continue")
        self.click("+ Add bill")
        self.input("Bill name").fill("Rent")
        self.input("Amount").fill("900")
        self.click("Continue")
        self.input("Flexible spending total").fill("600")
        self.click("Continue")
        self.fields().nth(1).fill("500")
        self.click("Continue")
        self.see("Monthly money left", "£1,000")
        self.click("Improve accuracy in full setup")
        assert self.page.evaluate(
            "(window.dataLayer || []).some(event => event[1] === 'Switched From Quick Plan to Full Setup')"
        )
        self.see("Quick Plan spending estimate: £600")
        self.click("+ Groceries")
        self.fields().nth(1).fill("200")
        self.see("Uncategorised remainder: £400")
        self.click("Use detailed categories only")
        assert not any(item.get("source") == "quick-plan" for item in self.storage()["budgetCategories"])

    def savings(self):
        for current, target, funded in [(0, "", False), (0, 0, False), (100, 500, False),
                                        (500, 500, True), (600, 500, True)]:
            self.full(self.base(savings=dict(current=current, emergencyTarget=target)))
            self.result()
            assert ("goal already funded" in self.text().casefold()) == funded, (current, target)

    def deadline(self):
        self.full(self.base(savings=dict(current=100, emergencyTarget=1300)))
        self.page.get_by_role("button", name="Custom", exact=True).last.click()
        months = self.input("Number of months")
        expect(months).to_have_value("")
        for draft in ["", "0", "6.", "1.5", "-1"]:
            months.fill(draft)
            expect(self.button("Continue")).to_be_disabled()
        for value in ["3", "6", "12"]:
            months.fill(value)
            expect(self.button("Continue")).to_be_enabled()
        months.fill("")
        expect(self.button("Continue")).to_be_disabled()
        months.fill("12")
        self.page.reload()
        self.click("Use full setup instead")
        self.click("Continue")
        expect(months).to_have_value("12")
        expect(self.page.get_by_role("button", name="Custom", exact=True).last).to_have_attribute("aria-pressed", "true")
        for value in ["3", "6", "12"]:
            self.click(f"{value} months")
            assert self.storage()["savings"]["timeframeMonths"] == int(value)
        self.click("No deadline")
        self.result()
        assert self.storage()["savings"]["timeframeMonths"] is None
        assert "your deadline:" not in self.text().casefold()

    def numeric(self):
        self.full(self.base())
        income = self.input("Income amount")
        income.fill("")
        expect(self.button("Continue")).to_be_disabled()
        income.press_sequentially("2500.")
        expect(income).to_have_value("2500.")
        expect(self.button("Continue")).to_be_disabled()
        income.press_sequentially("25")
        expect(self.button("Continue")).to_be_enabled()
        income.hover()
        self.page.mouse.wheel(0, 120)
        expect(income).to_have_value("2500.25")
        for field in [self.fields().nth(1), self.fields().nth(2), self.fields().nth(3)]:
            field.fill("-.")
            expect(self.button("Continue")).to_be_disabled()
            field.fill("0")
            expect(self.button("Continue")).to_be_enabled()
        self.click("Continue")
        self.click("+ Credit Card")
        self.fields().first.fill(".")
        expect(self.button("Continue")).to_be_disabled()
        self.fields().first.fill("0")
        self.click("Continue")
        self.page.get_by_role("button", name=re.compile("Rent.*£900")).first.click()
        self.fields().first.fill("12.")
        expect(self.button("Review Details")).to_be_disabled()

    def tracking(self):
        saved = self.base()
        saved["budgetCategories"] = [category(label, planned) for label, planned in
                                     [("Zero", 0), ("Over", 100), ("Equal", 100), ("Under", 100), ("None", 100)]]
        self.full(saved)
        self.result()
        self.see("£1,200")
        amount = self.page.get_by_placeholder("Amount", exact=True)
        self.page.get_by_label("Expense category").select_option("Zero")
        amount.fill("1.")
        expect(self.button("Add")).to_be_disabled()
        assert self.storage()["tracking"]["expenses"] == []
        for label, actual in [("Zero", "25"), ("Over", "125"), ("Equal", "100"), ("Under", "60")]:
            self.page.get_by_label("Expense category").select_option(label)
            amount.fill(actual)
            self.click("Add")
        self.see("£25 over budget", "Budget fully used", "£40 remaining", "£100 remaining", "£1,200")
        self.page.get_by_role("button", name="Delete recorded expense").first.click()
        assert len(self.storage()["tracking"]["expenses"]) == 3
        self.page.get_by_placeholder("What went well this week?").fill("Synthetic weekly")
        self.click("Save weekly check-in")
        self.page.get_by_placeholder("Overall month summary").fill("Synthetic monthly")
        self.click("Save monthly review")
        self.page.reload()
        tracking = self.storage()["tracking"]
        assert tracking["weeklyCheckIns"][0]["wins"] == "Synthetic weekly"
        assert tracking["monthlyReviews"][0]["summary"] == "Synthetic monthly"
        assert len(tracking["expenses"]) == 3
        self.click("Reset")
        self.click("Yes, Reset")
        assert self.storage()["income"] == ""
        assert self.storage()["tracking"]["expenses"] == []

    def pdf(self, *expected, absent=()):
        self.page.evaluate("window.print = () => { window.printInvoked = true; }")
        self.click("Export PDF")
        self.page.wait_for_function("window.printInvoked === true")
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "vayrity.pdf"
            self.page.pdf(path=pdf, format="A4", print_background=True)
            extracted = subprocess.check_output(["pdftotext", "-layout", pdf, "-"], text=True)
        normalized = re.sub(r"\s+", " ", extracted).casefold()
        for item in expected:
            assert item.casefold() in normalized, (item, normalized[:3500])
        for item in absent:
            assert item.casefold() not in normalized, item
        headings = {
            "financial snapshot", "primary action", "monthly plan", "priority debt",
            "action checklist", "recommendation", "repayment estimates",
        }
        for page in extracted.strip().split("\f"):
            last_line = page.strip().splitlines()[-1].strip()
            assert last_line.casefold() not in headings, last_line

    def strategy(self):
        saved = self.base(savings=dict(current=100, emergencyTarget=1300),
                          debts=[debt("High APR", 2500, 25, 30), debt("Small Balance", 1000, 10, 20)])
        self.full(saved)
        self.result()
        self.see("£617.50", "£332.50", "High APR")
        self.pdf("£617.50", "£332.50", "Send extra monthly cash to High APR")
        self.click("Back")
        self.click("Back")
        self.click("Snowball")
        self.click("Continue")
        self.click("Review Details")
        self.click("Generate My Plan")
        self.see("Snowball", "£617.50", "£332.50")
        self.pdf("Snowball", "£617.50", "£332.50", "Send extra monthly cash to Small Balance")

    def deficit(self):
        self.full(dict(income=1, budgetCategories=[category("Essentials", 1200)]))
        self.result()
        self.see("£1,199")
        self.pdf("Current monthly gap £1,199", "Suggested trim total £0",
                 "Balance after suggested trims -£1,199", "Get back to zero first")

    def variable(self):
        self.full(dict(income=500, incomeType="variable", incomePeriod="weekly", lowestIncome=1600,
                       budgetCategories=[category("Essentials", 600)]))
        self.result()
        self.see("£1,000")

    def legacy(self):
        saved = self.base(savings=dict(current=100, emergencyTarget=500, timeframeMonths=9))
        saved["budgetCategories"] = [category("ambiguous", 600, "Flexible Spending", "non-essential"),
                                     category("other", 200, "Groceries")]
        self.full(saved, "vayrity_app_data_v13")
        self.see("Number of months")
        expect(self.input("Number of months")).to_have_value("9")
        assert self.storage()["budgetCategories"][0]["source"] == "full-setup"
        self.click("Continue")
        self.click("Continue")
        self.click("Review Details")
        self.see("Day-to-day spending total: £800")
        self.click("Generate My Plan")
        self.see("£800")

        self.full(dict(income=2500, everydaySpending=350, savings=dict(emergencyTarget=500)),
                  "vayrity_app_data_v12")
        assert self.storage()["budgetCategories"][0]["amount"] == 350
        assert self.storage()["savings"]["emergencyTarget"] == 500
        self.result()
        self.see("£2,150")

    def break_even(self):
        self.full(dict(income=100, budgetCategories=[category("Essentials", 100)]))
        self.result()
        self.see("£0")
        assert "goal already funded" not in self.text().casefold()

    def portfolio(self):
        for principal, support in [(100, True), (1000, False)]:
            self.full(dict(income=35, debts=[debt("High APR", principal, 120, 5), debt("Other debt", 40, 0, 20)],
                           budgetCategories=[category("Everyday", 0)]))
            self.result()
            if support:
                self.see("Debt-free estimate with this plan: in 6 months")
            else:
                assert "debt-free estimate with this plan" not in self.text().casefold()
                assert "first likely payoff" not in self.text().casefold()
                self.pdf("High APR", "No payoff date estimated at these payments", absent=("first likely payoff",))


def main():
    failures = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM", "/usr/bin/chromium"))
        for width in map(int, os.environ.get("VAYRITY_TEST_WIDTHS", "1280,390").split(",")):
            for name in sys.argv[1:] or ("quick", "savings", "deadline", "numeric", "tracking",
                                          "strategy", "deficit", "variable", "legacy", "break_even", "portfolio"):
                context = browser.new_context(viewport={"width": width, "height": 900}, service_workers="block")
                try:
                    getattr(Suite(context), name)()
                    print(f"PASS {width} {name}", flush=True)
                except Exception as error:
                    failures.append((width, name))
                    print(f"FAIL {width} {name}: {error}", flush=True)
                finally:
                    context.close()
    assert not failures, failures


if __name__ == "__main__":
    main()
