# PMT-PRINT Local Print Agent

The agent runs on the shop PC and sends jobs to operating-system print queues. USB, Wi-Fi, Ethernet and Bluetooth printers work only when their installed OS driver exposes a queue that Windows Print Spooler or Linux CUPS can use. The agent does not implement raw printer protocols.

## Requirements

- Python 3.11+
- Windows: printer driver and SumatraPDF on PATH.
- Linux: printer driver, CUPS client tools (lp/lpstat), and LibreOffice for Office conversion.
- A reachable HTTPS backend (or the shop LAN URL for local operation).

Install dependencies:

    python -m pip install -r requirements.txt

List detected OS queues:

    python pmt_print_agent.py --list-printers

## Pairing

1. Sign in to the owner dashboard.
2. Open Agents and generate a one-time pairing code. It expires after 10 minutes.
3. On the shop PC, from this directory run:

    python pmt_print_agent.py --backend-url https://YOUR-API-HOST --pair-code ONE_TIME_CODE --printer "PRINTER QUEUE NAME"

4. Run the agent:

    python pmt_print_agent.py --printer "PRINTER QUEUE NAME"

The generated token is stored in the user's .pmt-print/agent.json file. Keep it private. Disable a lost or stolen agent from the owner dashboard.

## Start automatically

### Linux systemd

Edit pmt-print-agent.service so User and WorkingDirectory match the shop account and this folder. Copy it to /etc/systemd/system/ and enable it:

    sudo systemctl daemon-reload
    sudo systemctl enable --now pmt-print-agent
    sudo systemctl status pmt-print-agent

### Windows Task Scheduler

Create a task triggered at shop-PC startup or user logon. Run python.exe with the script path and printer argument. Use the same Windows account that owns the printer queues. Check the task's working directory and log file permissions.

## Safety and limitations

- Downloaded customer files are stored in a per-job temporary directory and removed after every dispatch attempt; only the local SQLite job-state ledger and diagnostic log remain. A persistent SQLite ledger records every received job ID. The same job ID is never dispatched twice by this agent.
- Timeouts, partial submissions and ambiguous network failures become Unknown and are not automatically retried.
- Linux CUPS completed-job history can confirm a job while that history is retained.
- Windows currently reports spooler submission only. Staff must physically verify output before marking an order complete.
- A completed CUPS state means the spooler reports completion; staff should still inspect paper output for jams, blank pages or quality failures.
- Only PDF/TXT are sent directly. Office formats require LibreOffice on the agent computer. Corrupt or unsupported files fail visibly.
- Test each paper size, duplex mode, colour mode and printer driver with non-customer documents before taking live orders.
