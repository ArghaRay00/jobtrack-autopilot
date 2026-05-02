"""Sender/subject rules that classify a thread as noise before LLM sees it.

Keeps the LLM bill low: 80%+ of inbox is promotional/transactional.
"""
from __future__ import annotations

import re

from .config import cfg

# Exact sender domain → noise. Substring match.
NOISE_DOMAINS: set[str] = {
    "naukri.com", "linkedin.com", "indeed.com", "glassdoor.com",
    "ambitionbox.com", "minis.naukri.com", "substack.com",
    "marketing.goindigo.in", "airindiaexpress.com", "web-spicejet.com",
    "uxcel.com", "educative.io", "dare2compete.news", "jobalertshub.com",
    "topmate.io", "quora.com", "beehiiv.com", "bytebytego",
    "axisbank.in", "axis.bank.in", "axisbankmail.bank.in",
    "icicibank.com", "hdfc.com", "hdfcfund.com", "hdfcbank.net",
    "nipponindia.email", "academia-mail.com",
    "id.apple.com", "email.apple.com", "insideapple.apple.com", "apple.com",
    "google-maps-noreply@google.com", "drive-shares-dm-noreply@google.com",
    "googlecommunityteam-noreply@google.com", "googleplay-noreply@google.com",
    "sc-noreply@google.com", "no-reply@accounts.google.com",
    "googlecloud@google.com", "noreply@google.com", "forms-receipts-noreply@google.com",
    "noreply-photos@google.com", "CloudPlatform-noreply@google.com",
    "discord.com", "scapiacards", "federalbank.co.in", "bobcard.co.in",
    "wb.gov.in", "airtel.com", "tataneuloan.tataneu.com", "tataneu.com",
    "imdb.com", "happyfares.in", "spicejet", "goibibo.com", "content.goibibo.com",
    "wakefit.co.in", "wakefit.co", "mailers.zomato.com", "zomato.com",
    "urbancompany.com", "uber.com",
    "mail.bookmyshow.com", "feature.bookmyshow.com", "info.bookmyshow.com",
    "abpweddings.com", "info.abpweddings.com", "shaadi.com", "matrimonials",
    "canva.com", "engage.canva.com", "traya.health", "updates.traya.health",
    "unstop.news", "mail.claude.com", "email.claude.com", "email.openai.com",
    "mail.anthropic.com", "replicate.email", "replicate.com",
    "feedback+customerio@warp.dev", "warp.dev",
    "oracle-mail.com", "oraclecloud.com",
    "list.maven.com", "notify.cloudflare.com", "em1.cloudflare.com",
    "eazydiner.com", "indiahikes.com", "postman.com",
    "tataplayfiber.co.in", "reservation@damodarriverretreat.in",
    "noreply@fnp.com", "moments.fnp.com", "gripinvest.in",
    "the-ken.com", "ckycindia.in", "info@digital.axisbankmail.bank.in",
    "noresponse@hdfcfund.com", "amazonpay.in", "instagram.com",
    "notify@x.com", "sc-noreply@google.com", "snapcards.federalbank.co.in",
    "upwork@email.upwork.com", "no-reply@outlier.ai", "no-reply@offers.scapia.cards",
    "info@support.total-environment.com", "hello@mail.wispr.ai",
    "payment@urbancompany.com", "reservation@", "ebill@airtel.com",
    "connect@wakefit.co.in", "no-reply@wakefit.co",
    "security@mail.instagram.com", "maccount@microsoft.com",
    "premium@academia-mail.com", "updates@academia-mail.com",
    "referrals@warp.dev", "alerts@axis.bank.in", "update@airtel.com",
    "help@happyfares.in", "noreply@happyfares.in", "tws@indiahikes.com",
    "google-gemini-noreply@google.com", "applecreatorstudio@insideapple.apple.com",
    "appletv@insideapple.apple.com", "applearcade@insideapple.apple.com",
    "marketresearch@insideapple.apple.com", "appleid@id.apple.com",
    "noreply@email.apple.com", "no_reply@email.apple.com",
    "happiness@moments.fnp.com", "support@porkbun.com", "search-api@brave.com",
    "invoice+statements@", "billing@replicate.email", "trials@postman.com",
    "product@postman.com", "jonsamp@expo.dev", "no-reply@email.claude.com",
    "feedback+customerio@", "noreply@unstop.news", "noreply@mailers.zomato.com",
    "noreply@content.goibibo.com", "noreply@update.goibibo.com",
    "noreply@promo.airindiaexpress.com", "mailers@marketing.goindigo.in",
    "marketing@engage.canva.com", "hello@updates.traya.health",
    "no-reply@uber.com", "no-reply@ambitionbox.com",
    "notifications-noreply@linkedin.com", "invitations@linkedin.com",
    "updates-noreply@linkedin.com", "messages-noreply@linkedin.com",
    "info@minis.naukri.com", "naukrialerts@naukri.com", "info@naukri.com",
    "job-invitesbmF1a3JpLmNvbQ==@naukri.com",
    "refactoring+monday-ideas@substack.com", "pragmaticengineer+",
    "noreply@zomato.com", "zerodha", "topcoder.com",
    "em@em1.cloudflare.com", "noreply@glassdoor.com",
    "no-reply@info.abpweddings.com", "matrimonials@shaadi.com",
    "account-update@shaadi.com", "scapiacards@federalbank.co.in",
    "donotreply@bobcard.co.in", "noreply3.rgmwb@wb.gov.in",
    "support@niyo-sales.freshdesk.com", "nimfupdates@",
    "no-reply@mail.bookmyshow.com", "no-reply@feature.bookmyshow.com",
    "no-reply@info.bookmyshow.com", "noreply@dare2compete.news",
    "community_marketing@hackerearth.com", "mails@hackerearth.com",
    "support@educative.io", "zach.m@educative.io", "learn@uxcel.com",
    "notifications@tataplayfiber.co.in",
    "financialgoalsplanning-space@quora.com", "digest-noreply@quora.com",
    "drive-shares-dm-noreply@google.com",
    "e-tradealerts-donotreply@etrade.com", "etrade.com",
    "info@content.goibibo.com",
}

# Subject patterns that indicate mass/platform mail (not human recruiter)
NOISE_SUBJECT_PATTERNS = [
    re.compile(r"^✉️ Job \|", re.I),
    re.compile(r"^⏰ Exciting Job Opportunity", re.I),
    re.compile(rf"^{re.escape(cfg.candidate.name or 'Candidate')}\s*,\s*(New|Top|Urgent)", re.I),   # Naukri-style "<name>, New jobs..." alerts
    re.compile(r"Axis Bank Credit Card", re.I),
    re.compile(r"FLEXI EMI", re.I),
    re.compile(r"your Axis Bank", re.I),
    re.compile(r"Summer Sale", re.I),
    re.compile(r"weekly performance", re.I),
    re.compile(r"profile views?$", re.I),
    re.compile(r"Someone just viewed your profile", re.I),
    re.compile(r"^Bill for your Airtel", re.I),
    re.compile(r"payment receipt", re.I),
    re.compile(r"Order Receipt", re.I),
    re.compile(r"Welcome to the Max plan", re.I),
    re.compile(r"Apple (TV|Arcade|Creator)", re.I),
    re.compile(r"Security alert$", re.I),
    re.compile(r"Your (Sunday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday) .* trip with Uber", re.I),
    re.compile(r"^Your recent (Apple|purchase)", re.I),
    re.compile(r"Payment Summary for your Service with Urban Company", re.I),
    re.compile(r"Zomato order", re.I),
    re.compile(r"^You missed ", re.I),
    re.compile(r"3 (AI features|free months)", re.I),
    re.compile(r"^Google Verification Code", re.I),
]


def is_noise(sender: str, subject: str, senders_json: list[str] | None = None) -> tuple[bool, str | None]:
    """Return (is_noise, reason). Reason is the matching rule for audit."""
    sender_lower = (sender or "").lower()
    subject = subject or ""

    for dom in NOISE_DOMAINS:
        if dom.lower() in sender_lower:
            return True, f"sender_blocklist:{dom}"

    if senders_json:
        for s in senders_json:
            s_l = (s or "").lower()
            for dom in NOISE_DOMAINS:
                if dom.lower() in s_l:
                    return True, f"sender_blocklist:{dom}"

    for pat in NOISE_SUBJECT_PATTERNS:
        if pat.search(subject):
            return True, f"subject_pattern:{pat.pattern}"

    return False, None
