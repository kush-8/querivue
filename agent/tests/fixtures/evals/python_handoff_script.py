import pandas as pd
df = pd.read_csv('handoff_data.csv')
result = df.groupby('category')['amount'].sum().to_dict()
print(result)
