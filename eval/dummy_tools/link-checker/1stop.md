# Link Checker

Link Checker visits every page of a website and lists the broken links it finds.

## What it can do

- Find broken links on a website, starting from the home page.
- Show the page where each broken link is and the error code.
- Save the list of broken links as a CSV file.

## How to run it

    node check.js https://example.com

## Limitations

- It does not repair links.
- It cannot open pages behind a login.

## Files

- `check.js` starts the check.
- `lib/crawl.js` visits the pages.
