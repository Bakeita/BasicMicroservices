import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
ACT = ["Client", "Order Service", "Warehouse Service"]
def draw(fn, title, msgs):
    fig, ax = plt.subplots(figsize=(11, 0.55 * len(msgs) + 2.2)); ax.axis("off")
    xs = {a: i * 4.2 for i, a in enumerate(ACT)}; top = 0; bottom = -(len(msgs) + 1)
    for a, x in xs.items():
        ax.text(x, 0.6, a, ha="center", va="center", fontsize=11, fontweight="bold", bbox=dict(boxstyle="round", fc="#e0e7ff", ec="#4f46e5"))
        ax.plot([x, x], [0, bottom], color="#94a3b8", lw=1, ls="--")
    for i, (a, b, t, kind) in enumerate(msgs, 1):
        y = -i
        if a == b:
            ax.annotate("", xy=(xs[a] + .05, y - .35), xytext=(xs[a] + .05, y), arrowprops=dict(arrowstyle="->", color="#475569", connectionstyle="arc3,rad=-1.2"))
            ax.text(xs[a] + .7, y - .15, t, fontsize=9, va="center"); continue
        ls = "--" if kind == "ret" else "-"
        col = {"call": "#4f46e5", "ret": "#64748b", "bad": "#dc2626", "comp": "#d9731a"}[kind]
        ax.annotate("", xy=(xs[b], y), xytext=(xs[a], y), arrowprops=dict(arrowstyle="->", color=col, ls=ls, lw=1.6))
        ax.text((xs[a] + xs[b]) / 2, y + .13, t, ha="center", fontsize=9, color=col)
    ax.set_xlim(-2, 10.5); ax.set_ylim(bottom - .3, 1.2); ax.set_title(title, fontsize=12, fontweight="bold")
    fig.savefig(fn, dpi=130, bbox_inches="tight"); plt.close(fig)
C, O, W = ACT
draw("seq_create.png", "Create order (success and 'out of stock' branch)", [
 (C, O, "POST /orders {customerId, items[]}", "call"),
 (O, O, "validate; INSERT order (CREATED)", "call"),
 (O, W, "POST /reservations (per line) + Bearer + X-Correlation-Id", "call"),
 (W, O, "201 reservation (name, price)   |  409 INSUFFICIENT_STOCK", "ret"),
 (O, W, "[line N refused] release lines 1..N-1", "comp"),
 (O, O, "status = CONFIRMED  |  REJECTED (+reason)", "call"),
 (O, O, "write integration_log, audit_log", "call"),
 (O, C, "201 Order {status: CONFIRMED | REJECTED}", "ret")])
draw("seq_cancel.png", "Cancel order (compensation) and delivery", [
 (C, O, "PUT /orders/{id}/cancel", "call"),
 (O, O, "check status in (CREATED, CONFIRMED) else 409", "call"),
 (O, W, "POST /reservations/{rid}/release (each line)", "comp"),
 (W, O, "200 RELEASED; stock_log RELEASE; available restored", "ret"),
 (O, O, "status = CANCELLED", "call"),
 (O, C, "200 Order {status: CANCELLED}", "ret"),
 (C, O, "PUT /orders/{id}/status {DELIVERED}   (CONFIRMED only)", "call"),
 (O, W, "POST /reservations/{rid}/confirm (each line)", "call"),
 (W, O, "200 CONFIRMED; stock_log DEDUCT; quantity -= n", "ret")])
