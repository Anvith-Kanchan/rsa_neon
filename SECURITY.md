# Security policy

## Reporting a vulnerability

Do not open a public issue for a suspected vulnerability. Use GitHub's private vulnerability reporting for this repository, include the affected branch/commit, impact, reproduction steps and any safe proof of concept. Do not include real customer data, API tokens or production secrets.

## Supported release line

Security fixes are applied to the maintained production branch first and then backported where appropriate. Rotate any exposed credential immediately; removing it from Git history does not make it safe again.

## Deployment security

Review `docs/PRODUCTION_SECURITY_BASELINE.md` and `docs/PRODUCTION_DEPLOYMENT.md` before exposing a deployment to the internet. The project does not claim an independent penetration test or formal OWASP/ASVS certification.
