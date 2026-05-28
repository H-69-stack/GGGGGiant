import pandas as pd


def df_to_dict(df):
    """
    Convert a parameter DataFrame to a dictionary.
    Supports both ('Parameter', 'Value') and ('参数', '值') column formats.
    """
    result = {}
    if df is None or df.empty:
        return result

    if 'Parameter' in df.columns and 'Value' in df.columns:
        for _, row in df.iterrows():
            result[row['Parameter']] = row['Value']
    elif '参数' in df.columns and '值' in df.columns:
        for _, row in df.iterrows():
            result[row['参数']] = row['值']
    return result


def dict_to_df(params_dict, columns=('参数', '值')):
    """Convert a dictionary to a parameter DataFrame."""
    return pd.DataFrame({
        columns[0]: list(params_dict.keys()),
        columns[1]: list(params_dict.values())
    })


def normalize_params_df(df):
    """
    Normalize a parameter DataFrame to always use ('参数', '值') columns.
    """
    if df is None or df.empty:
        return df
    if 'Parameter' in df.columns and 'Value' in df.columns:
        df = df.rename(columns={'Parameter': '参数', 'Value': '值'})
    return df
