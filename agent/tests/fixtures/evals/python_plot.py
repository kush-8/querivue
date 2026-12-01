"""
Python execution fixture for integration testing.
This script generates a chart artifact and tabular evidence from input data.
"""

import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import pyarrow.parquet as pq
import os

# Read input evidence
# The evidence files are named: input_{evidence_id}.parquet
# We'll use the first available evidence file

evidence_files = [f for f in os.listdir('.') if f.startswith('input_') and f.endswith('.parquet')]
if evidence_files:
    df = pd.read_parquet(evidence_files[0])
else:
    # Create sample data if no input
    df = pd.DataFrame({
        'category': ['A', 'B', 'C', 'A', 'B', 'C', 'A', 'B'],
        'value': [10.5, 20.3, 15.7, 30.2, 25.8, 18.9, 22.1, 28.4],
        'quantity': [100, 200, 150, 300, 250, 180, 220, 280]
    })

# Compute aggregations for evidence output
agg_df = df.groupby('category').agg(
    total_value=('value', 'sum'),
    avg_value=('value', 'mean'),
    count=('value', 'count'),
    total_quantity=('quantity', 'sum')
).reset_index()

# Write numerical evidence
agg_df.to_parquet('output_aggregation.parquet', index=False)

# Create a chart
fig, ax = plt.subplots(figsize=(8, 6))
categories = agg_df['category'].tolist()
values = agg_df['total_value'].tolist()

bars = ax.bar(categories, values, color=['#1f77b4', '#ff7f0e', '#2ca02c'])
ax.set_xlabel('Category')
ax.set_ylabel('Total Value')
ax.set_title('Total Value by Category')

# Add value labels on bars
for bar, val in zip(bars, values):
    ax.text(bar.get_x() + bar.get_width()/2, bar.get_height() + 0.5,
            f'{val:.1f}', ha='center', va='bottom')

fig.savefig('output_chart.png', dpi=100, bbox_inches='tight')
plt.close(fig)

# Also create a line chart for time series if date column exists
if 'date' in df.columns:
    df['date'] = pd.to_datetime(df['date'])
    ts_agg = df.groupby('date').agg(
        daily_total=('value', 'sum')
    ).reset_index()

    fig2, ax2 = plt.subplots(figsize=(8, 6))
    ax2.plot(ts_agg['date'], ts_agg['daily_total'], marker='o', color='#d62728')
    ax2.set_xlabel('Date')
    ax2.set_ylabel('Daily Total')
    ax2.set_title('Daily Total Value Over Time')
    ax2.tick_params(axis='x', rotation=45)
    fig2.savefig('output_timeseries.png', dpi=100, bbox_inches='tight')
    plt.close(fig2)