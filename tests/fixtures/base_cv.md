# Kaka Patel

**Head of AI | Forward Deployed AI Engineering, Automation and Platform**

Wolverhampton, UK | 07739049134 | ouaickaka@icloud.com | linkedin.com/in/kakapatel

## Profile

Head of the AI Team for an FCA- and SRA-regulated UK consumer claims group with more than 200,000 clients, 500,000 cases and 200 staff. I work hands-on with the operations and marketing teams to find where work is slow or error-prone, build AI systems inside the tools they already use, and measure the result against live cases. I set AI direction with the directors, lead a team of four and stay in the code. Promoted three times in just over two years, from the operations floor to leading the function.

## Key Achievements

- Technical lead of the group's AI automation and CRM programme, which removed manual handling across more than 1 million cases while operating costs fell from £6m to £3.8m and net profit grew 11%
- Redesigned the claim email pipeline so 41,524 emails were processed in half a day, against 17,730 in two and a half days before, and cut AI processing failures from 24% to 0.05%
- Launched a self-serve AI app platform across four departments, where 8 non-technical staff built 12 working apps in the first week using secure, read-only company data, at no extra cost. It now hosts more than 20 business apps written by staff across the company
- Set engineering standards across more than 30 code repositories, with every change reviewed and tested, and cut deployment time from up to 29 minutes to about 4
- Independent security research on a consumer IoT camera: found three unauthenticated vulnerabilities, including an ASLR-defeating kernel log leak and a reproducible denial of service, and traced all of them to one authorisation-ordering defect. Reported to the vendor under coordinated disclosure, after testing and refuting four other plausible attack paths rather than claiming them

## Experience

### Head of the AI Team, AI Process Implementation Manager
Tanan Tech Group, UK consumer claims | Wolverhampton | Aug 2026 – Present

*Own the group's AI, automation and internal engineering platform; report to the directors.*

- Lead a team of four across AI, data and marketing technology. Hired two engineers end to end, onboarded three, and run hiring for AI, data and IT support roles, sitting on interviews with more than 15 candidates. Developed a colleague from an admin role into the owner of the group's email marketing
- Built and ran the group's AI assistant platform for claims operations, used by staff in 821 conversations and 56,000 agent messages, until December 2026, when it was replaced by a new claim-form decision service I built that checks flight and weather data first: 91% of decisions were sent without manual review in its first days at about $0.0005 a case
- Designed and led the group's email and evidence data platform: nearly 800,000 emails and 810,000 attachments from 15 company mailboxes into searchable data, with about 594,000 emails classified by AI and linked to client cases
- Built an AI code reviewer that reviewed 3,650 code changes in its first eight weeks at about 10p each, catching 27 critical issues such as leaked passwords and API keys before the changes were merged. Extended it to scan 50 projects weekly for vulnerable packages and to merge routine updates automatically, with more than 100 merged in its first month, while I reviewed and merged every major version upgrade myself
- Built 12 connectors that give ChatGPT and Claude safe read-only access to company systems, including the case management system, client emails, the support desk and email marketing, which handled more than 500,000 requests in their first month on Cloudflare
- Built the internal platform the tech team runs on: a documentation site that replaced Notion, monitoring that checks 53 production and internal services every minute from several regions with alerts to Slack, cloud infrastructure managed as code with access locked down by default, and single sign-on across 125 internal sites and apps
- Led security and AI governance: ran an authorised AI-led security review of company platforms, found and fixed publicly exposed internal rule documents and stale DNS records open to subdomain takeover, and secured approved access to restricted security-testing AI models from both Anthropic and OpenAI to test the new client account area before launch
- Act as the technical lead across the business: signed off the release of the redesigned website form customers use to start a compensation claim, lead the AI classification of incoming claim emails, restricted internal web apps to company networks with Cloudflare Zero Trust, and handle access, infrastructure and vendor requests across AWS, Microsoft 365 and Cloudflare
- Led cost and vendor decisions: costed Zendesk's outcome-based pricing at a minimum of £20,800 a year for flight delay clients alone (24,415 clients) before more than 116,000 airline and court tickets, and avoided a Zendesk contract of about £21,000 a year for 32 seats by showing the existing system met 104 of 114 requirements. Saved £5.4k a year replacing Notion, cut SMS spend from $1,155 to $170 a month, compared WhatsApp, SMS and email costs across six countries, and review marketing and technology spend as an ongoing part of the role
- Moved four brand websites from Docker on AWS ECS to Cloudflare Workers, rebuilt on Vite, React Router and strict TypeScript with prerendered translations, browser tests and dependency advisories cleared
- Created a shared design system of 78 components and 12 page patterns and rolled it out across the company's customer-facing websites. Led the new online account area where clients track their claims, with the first phase live in December 2026: more than 20,000 clients have signed in, about 2,900 in the last month. Built the sign-up and renewal flows for a paid add-on product, lifting average client value from £440 to £512

### Marketing Technology Architect
Tanan Tech Group | Wolverhampton | Sep 2025 – Aug 2026

*New role created on my proposal: owned the technology and roadmap behind the company's customer websites, sign-up flows, communications and campaigns.*

- Lead developer on the online sign-up process for car finance claims across three consumer brands, with identity checks, encrypted signature links and rate limiting; it has taken more than 120,000 online claims. Built the back-office CRM for the car finance team
- Designed the offline mailer pipeline that turns scanned claim forms into validated claims, covering OCR, barcode and signature extraction, identity and credit bureau checks and deduplication, and has processed more than 290,000 offline claims
- Designed a rules engine that decides automatically whether a new claim is eligible and not a duplicate. It has prepared more than 65,000 claims for sending, validated with zero errors on live cases
- Automated document checking with LLM vision: 81.5% of 5,838 signed client authorisation documents verified automatically; 11,634 airline claim rejections answered automatically at about 15p each
- Evaluated AI output against a hand-checked sample of 300 live emails, showing the model flagged 12% as complaints when only about 1% were genuine
- Built the automated email and SMS messaging for four consumer brands, which has sent more than 1.2 million messages to clients since mid-2024
- Audited $68.5k of AI spend and set per-user AI budgets, and lifted weekly campaign response from 10% to 27%

### Earlier roles: Marketing Executive and Administrative Officer
Your Claim Matters | Wolverhampton | Jun 2024 – Aug 2025

- Took ownership of all client communications, moving 87,000 client profiles onto automated email and WhatsApp messaging, and collected 1,014 missing documents from 7,026 clients
- Taught myself software engineering and rebuilt the company's main consumer website in React; promoted three times in just over two years: Administrative Officer, Marketing Executive, Marketing Technology Architect, Head of the AI Team

## Projects

**OUAIC — ouaic.com** | 2026 – Present

- Built and launched an AI visibility check for local businesses: it asks ChatGPT, Perplexity and Google AI Overviews the questions customers ask, then scores whether the business is named, who is named instead and what to fix. Free checks, paid reports, weekly tracking, Stripe billing and passwordless accounts run self-serve
- Built the full stack on Cloudflare Workers with TanStack Start, D1, R2 object storage, Workflows and cron; the scoring uses a documented statistical method (Wilson score intervals, bootstrap confidence, DCG rank weighting and Benjamini–Hochberg false-discovery control)

**Homelab — github.com/ouaickaka/homelab** | 2026 – Present

- Self-hosted Ubuntu server running 17 Docker services (media automation and streaming, self-hosted search, network-wide ad-blocking DNS, reverse proxy with SSL, VPN-protected downloads with a kill switch, remote-access VPN and a game server), deployed by a one-command installer covering packages, Docker, SSH, firewall and hardware transcoding, with unattended security updates

**Shirokuma Cafe 続 — github.com/ouaickaka/shirokuma-cafek-zoku** | 2026

- Built a pipeline that turns anime video and Japanese subtitles into an audio-first language-learning site: parses subtitle timings, clips audio per line, translates with Claude into resumable JSON, and runs a Dockerised static site covering 51 episodes. A rebuild of the original Shirokuma Café project, crediting its author

## Skills

**AI:** LLM applications, AI assistants and agents, Claude and OpenAI APIs, Model Context Protocol, prompt engineering, AI evaluation on live data, AI code review, AI cost control and governance  
**Cloud and platform:** Cloudflare Workers, Zero Trust access, D1, Terraform, Docker, AWS ECS, SES and Lambda, GitLab CI/CD  
**Engineering:** TypeScript, JavaScript, React, Node.js, Python, FastAPI, SQL, PostgreSQL, MongoDB, Playwright  
**Data:** medallion data pipelines, ETL, email and document processing at scale  
**Leadership:** AI strategy, line management, hiring, engineering standards, change control, vendor and agency management, director reporting

## Education and Certifications

BA (Hons) Accounting and Finance, Birmingham City University, 2018 – 2022  
Anthropic: Claude Code in Action; Claude with the Anthropic API; Introduction to Model Context Protocol; Model Context Protocol: Advanced Topics. IBM: Python for Data Science, AI & Development; Generative AI: Elevate your Software Development Career.
