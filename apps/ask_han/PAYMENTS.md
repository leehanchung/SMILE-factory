# Optional tips (Stripe Payment Link)

After an answer, ask_han can show a **voluntary** tip link. Tipping never gates,
delays or changes an answer. The app stores no payment data; Stripe hosts the
checkout and handles card details.

## Setup

1. In the Stripe Dashboard, create a Payment Link for a product with a
   customer-chosen price ("Let customers choose what to pay") or a small fixed
   amount. Docs: <https://docs.stripe.com/payment-links> and
   <https://docs.stripe.com/payment-links/create>.
2. Set the link as `ASK_HAN_TIP_URL` in the deployment environment, for example
   `https://buy.stripe.com/abc123`.
3. Leave it unset to disable tipping.

`ask_han.payments.tip_url()` returns the URL or `None`. It accepts only
`https://buy.stripe.com/<id>` (optional port 443). It rejects other schemes and
hosts, userinfo, other ports, query strings and fragments (so no
`prefilled_email` or other personal data), whitespace and malformed paths. Any
invalid value silently disables tipping. The returned URL is rebuilt from the
validated parts. Never append user details to it.

## Verify in a sandbox (no real money)

1. Create the Payment Link in a Stripe sandbox / test mode account (test links
   look like `https://buy.stripe.com/test_...`). Docs:
   <https://docs.stripe.com/test-mode> and <https://docs.stripe.com/sandboxes>.
2. Set `ASK_HAN_TIP_URL` to that test link and open it.
3. Pay with test card `4242 4242 4242 4242`, any future expiry and any CVC.
   Docs: <https://docs.stripe.com/testing>.
4. Confirm the payment appears in the sandbox Dashboard. Switch to the live link
   only when ready.
5. Run `make test` (or `uv run pytest -q`) from `apps/ask_han`.
