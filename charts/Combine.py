"""Join the 9 thesis charts into 3 images (3 charts each) for easy sharing.

Run from the project folder (where charts_out and charts_delete are):
    python make_sheets.py
Creates: sheet_1.png, sheet_2.png, sheet_3.png
"""
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.image as mpimg
import matplotlib.pyplot as plt

SHEETS = [
    [
        ("charts_out/1_outcomes_eks_7d.png", "1. Outcomes (EKS, 7 days)"),
        ("charts_out/2_rates_eks_7d.png", "2. Rates (EKS, 7 days)"),
        ("charts_out/3_clear_vs_hard_eks_7d.png", "3. Clear vs hard (EKS, 7 days)"),
    ],
    [
        ("charts_out/7_test_case_grid_eks_7d.png", "4. Test case grid (EKS, 7 days)"),
        ("charts_out/4_time_limits_eks.png", "5. Time limits (EKS)"),
        ("charts_out/5_clouds_7d.png", "6. EKS vs AKS (7 days)"),
    ],
    [
        ("charts_out/6_run_time.png", "7. Run time"),
        ("charts_delete/1_outcomes_aks_7d.png", "8. DELETE MODE outcomes (AKS, 7 days)"),
        ("charts_delete/7_test_case_grid_aks_7d.png", "9. DELETE MODE test case grid (AKS, 7 days)"),
    ],
]


def make_sheet(items, out_name):
    fig, axes = plt.subplots(len(items), 1, figsize=(12, 7 * len(items)))
    for ax, (path, title) in zip(axes, items):
        ax.axis("off")
        if os.path.exists(path):
            ax.imshow(mpimg.imread(path))
            ax.set_title(title, fontsize=16, fontweight="bold")
        else:
            ax.set_title(f"MISSING: {path}", fontsize=16, color="red")
    plt.tight_layout()
    plt.savefig(out_name, dpi=110)
    plt.close(fig)
    print(f"saved {out_name}")


if __name__ == "__main__":
    for i, items in enumerate(SHEETS, start=1):
        make_sheet(items, f"sheet_{i}.png")