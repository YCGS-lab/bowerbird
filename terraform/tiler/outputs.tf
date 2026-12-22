output "url" {
  description = "Public URL (CloudFront)"
  value       = "https://${aws_cloudfront_distribution.this.domain_name}"
}

output "distribution_id" {
  value = aws_cloudfront_distribution.this.id
}

output "deployments" {
  description = "Regional deployments (API Gateway endpoints reject requests that don't come through CloudFront)"
  value = {
    for k, m in { nasa = module.nasa, noaa = module.noaa, ecmwf = module.ecmwf } : k => {
      region           = m.region
      api_endpoint     = m.api_endpoint
      function_name    = m.function_name
      live_version     = m.live_version
      image            = var.packaging == "image" ? "${local.repositories[k]}:${local.image_tag}" : null
      package_type     = m.package_type
      lookup_table     = m.lookup_table
      prune_function   = m.prune_function_name
      router_function  = m.router_function_name
    }
  }
}

output "example_urls" {
  description = "One request per dataset preset"
  value = {
    for id, ds in local.catalog.datasets :
    id => "https://${aws_cloudfront_distribution.this.domain_name}/datasets/${id}/${keys(ds.renders)[0]}/WebMercatorQuad/tilejson.json"
  }
}

output "cors_origins" {
  description = "Origins allowed in CORS."
  value       = var.cors_origins
}

output "guard" {
  description = "Cost guard: alert topic, kill switch function (us-east-1) and budget"
  value = var.guard ? {
    alert_topic   = aws_sns_topic.alerts[0].arn
    kill_function = aws_lambda_function.kill[0].function_name
    budget        = try(aws_budgets_budget.guard[0].name, null)
  } : null
}

output "pmtiles" {
  description = "Hybrid dispatcher: each deployment's PMTiles bucket and Batch queue (scripts/pmtiles/submit.py --config)"
  value = var.pmtiles ? {
    buckets = {
      for k, m in { nasa = module.pmtiles_store_nasa[0], noaa = module.pmtiles_store_noaa[0], ecmwf = module.pmtiles_store_ecmwf[0] } :
      k => { bucket = m.bucket, region = m.region }
    }
    batch = {
      for k, m in { nasa = module.pmtiles_batch_nasa[0], noaa = module.pmtiles_batch_noaa[0], ecmwf = module.pmtiles_batch_ecmwf[0] } :
      k => { region = m.region, job_queue = m.job_queue, job_definition = m.job_definition, log_group = m.log_group }
    }
  } : null
}
