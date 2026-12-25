# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A user signs in, uploads a document and reads its results, all in the web UI."""

from harness import browser, users

SECONDS = 1000


def test_upload_a_document_and_view_its_results(scenario):
    # Here, because the file has to be collected where no browser is installed.
    from playwright.sync_api import expect

    profile = scenario.install_profile()
    deployment = scenario.deployment
    users.first_login(deployment)

    with browser.page(deployment) as page:
        page.get_by_placeholder("Enter your Username").fill(users.ADMIN_EMAIL)
        page.get_by_placeholder("Enter your Password").fill(users.PASSWORD)
        page.get_by_role("button", name="Sign in").click()
        page.get_by_role("button", name="Skip").click()
        page.get_by_role("button", name="Enter IDP Console").click()

        page.get_by_role("link", name="Upload Documents").first.click()
        folder = f"{scenario.name}/{deployment.run}"
        page.get_by_label("Optional folder prefix").fill(folder)
        page.get_by_role("button", name="default (Active)").click()
        page.get_by_role("option", name=profile).click()
        page.locator('input[type="file"]').first.set_input_files(
            {
                "name": "letter.pdf",
                "mimeType": "application/pdf",
                "buffer": scenario.pdf("letter"),
            }
        )
        page.get_by_role("button", name="Upload (1 file)").click()
        page.get_by_text("Uploaded successfully").wait_for()

        page.get_by_role("link", name="Document List").first.click()
        document = page.get_by_role("link", name=f"{folder}/letter.pdf")
        row = page.get_by_role("row").filter(has=document)
        row.get_by_text("COMPLETED").wait_for(timeout=90 * SECONDS)
        document.click()
        page.get_by_role("button", name="Actions for section 1").click()
        page.get_by_role("menuitem", name="Edit Data").click()

        page.get_by_text("Document Data").wait_for()
        fields = page.locator('main input[type="text"]')
        expect(fields.nth(0)).to_have_value("Northwind Legal")
        expect(fields.nth(1)).to_have_value("NL-2207")
        assert fields.count() == 2
