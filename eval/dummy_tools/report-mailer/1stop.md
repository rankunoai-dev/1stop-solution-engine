# Report Mailer

Report Mailer builds the weekly traffic report of a client as a PDF and emails it.

## What it can do

- Build a weekly PDF report from the traffic numbers of a client.
- Email the PDF report to a list of people every Monday.
- Put the logo of the client on the first page.

## How to run it

    docker run --env-file .env report-mailer

## Settings

`config.yaml` holds the list of people, the day and the logo.

## Limitations

- It does not post to Slack or Teams.
- It sends reports weekly, never hourly.
