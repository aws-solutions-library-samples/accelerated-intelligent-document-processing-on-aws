# Save Reporting Data Lambda

This Lambda function is responsible for saving document evaluation data to the reporting bucket in Parquet format. It's designed to be a standalone function that can be invoked by the EvaluationFunction or other components that need to save evaluation data.

## Purpose

The function takes a serialized Document object and saves its evaluation data to the reporting bucket in three separate Parquet files:

1. Document level metrics
2. Section level metrics
3. Attribute level metrics

## Input

The function expects an event with the following structure:

```json
{
  "document": {
    // Serialized Document object with evaluation results
  },
  "reporting_bucket": "reporting-bucket-name"
}
```

## Output

The function returns a response with the following structure:

```json
{
  "statusCode": 200,
  "body": "Successfully saved evaluation data to reporting bucket"
}
```

## Error Handling

S3 writes that are throttled (`SlowDown`) or fail transiently are retried within
bounds (see `idp_common/reporting/s3_retry.py`). A data set that still is not saved is
logged at ERROR and counted in the `ReportingDataNotSaved` metric (dimension
`DataSet`), and the function answers 200 with the data set named in `notSaved`. A data
set that was saved but whose earlier-named object could not be removed (a writer
result with `earlierObjectsLeft`) is logged at ERROR and counted the same way, and is
not named in `notSaved`, because its rows were saved.

If the request itself cannot be processed, the function logs an error and returns a
non-200 status code and an error message. Only an unexpected failure (status 500)
also counts every requested data set in `ReportingDataNotSaved`; a request with no
document or no reporting bucket is answered 400 and counts nothing:

```json
{
  "statusCode": 500,
  "body": "Error saving evaluation results to reporting bucket: <error message>"
}
```

## Dependencies

- boto3: AWS SDK for Python
- pyarrow: Library for working with Arrow columnar format and Parquet files
