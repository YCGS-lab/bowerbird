# One CloudFront distribution in front of the three regional APIs. Each
# dataset preset (/datasets/{id}/*) goes to the deployment named in
# tiler/src/ycgs_titiler/datasets.yaml; /cmr/* goes to the NASA deployment;
# everything else to the NOAA (us-east-1) deployment, which serves the catalog.

# region routes
locals {
  catalog = yamldecode(file("${local.app_dir}/src/ycgs_titiler/datasets.yaml"))

  origins = {
    nasa  = module.nasa.api_domain
    noaa  = module.noaa.api_domain
    ecmwf = module.ecmwf.api_domain
  }

  # Origin Shield in each origin's region, or the nearest one that has it
  # (not every region does: us-west-1 and eu-south-1 don't).
  shield_region_for = { "us-west-1" = "us-west-2", "eu-south-1" = "eu-central-1" }
  origin_regions = {
    nasa  = module.nasa.region
    noaa  = module.noaa.region
    ecmwf = module.ecmwf.region
  }
  shield_regions = { for k, r in local.origin_regions : k => lookup(local.shield_region_for, r, r) }

  # OGC API (dispatcher): each product id starts with its dataset ("nisar-hh"),
  # so /collections/{dataset}-* and /xyz/{dataset}-* go to the dataset's
  # deployment; noaa (the default) serves the rest and /collections itself.
  products     = yamldecode(file("${local.app_dir}/src/ycgs_titiler/ogc/products.yaml")).products
  ogc_datasets = { for id, p in local.products : p.dataset => p.deployment... if p.deployment != "noaa" }
  ogc_routes = var.ogc ? flatten([
    for d, deps in local.ogc_datasets : [
      { path = "/collections/${d}-*", origin = deps[0] },
      { path = "/xyz/${d}-*", origin = deps[0] },
    ]
  ]) : []

  routes = concat(
    [{ path = "/cmr/*", origin = "nasa" }],
    [for id, ds in local.catalog.datasets : { path = "/datasets/${id}/*", origin = ds.deployment }],
    local.ogc_routes,
  )

  cors_any = contains(var.cors_origins, "*")
}
# endregion routes

# region viewer-host
# Pass the viewer's Host on (API Gateway needs its own Host header), so URLs
# the app builds (TileJSON) point at CloudFront. With the OGC API, a browser
# opening the root (Accept: text/html) is sent to the documentation (/docs);
# other clients get the JSON landing page. A map or map tile asked for by
# media type (Accept: image/tiff) gets the same request with f=tif. Done here,
# before the cache, so the cache key needs no Accept header. The rules are
# those of negotiate() in ogc/router.py (tests/test_ogc_maps.py compares them).
resource "aws_cloudfront_function" "viewer_host" {
  name    = "${var.name}-viewer-host"
  runtime = "cloudfront-js-2.0"
  comment = "Copy Host to X-YCGS-Host; browsers on / to /docs; Accept to f= on maps"
  publish = true
  code    = <<-EOT
    var MEDIA = { 'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp', 'image/tiff': 'tif' };
    var MAP = /^\/collections\/[^\/]+\/map(\/tiles\/\w+\/\d+\/\d+\/\d+)?$/;
    // The format an Accept header asks for by name, or null where anything will do.
    function negotiate(accept, profile) {
      if (/text\/html|image\/avif|image\/apng/.test(accept)) return null; // a browser
      var best = 0, format = null, any = 0;
      accept.split(',').forEach(function (item) {
        var parts = item.split(';').map(function (v) { return v.trim(); });
        var q = 1;
        parts.slice(1).forEach(function (v) { if (v.indexOf('q=') === 0) q = parseFloat(v.slice(2)) || 0; });
        if (parts[0] === '*/*' || parts[0] === 'image/*') any = Math.max(any, q);
        else if (MEDIA[parts[0]] && q > best) {
          best = q;
          format = MEDIA[parts[0]];
          if (format === 'tif' && (item + profile).indexOf('cloud-optimized') !== -1) format = 'cog';
        }
      });
      return format && best >= any ? format : null;
    }
    function handler(event) {
      var request = event.request;
      %{if var.ogc~}
      var accept = request.headers.accept;
      if (request.uri === '/' && accept && accept.value.indexOf('text/html') !== -1) {
        return { statusCode: 302, statusDescription: 'Found',
                 headers: { location: { value: '/docs' }, 'cache-control': { value: 'max-age=300' } } };
      }
      var map = accept && !request.querystring.f && request.uri.match(MAP);
      if (map) {
        var profile = request.headers['accept-profile'];
        var format = negotiate(accept.value.toLowerCase(), profile ? profile.value.toLowerCase() : '');
        // PNG is a map's default already: one cache entry; a tile's is its provider's own format
        if (format && (map[1] || format !== 'png')) request.querystring.f = { value: format };
      }
      %{endif~}
      request.headers['x-ycgs-host'] = { value: request.headers.host.value };
      return request;
    }
  EOT
}
# endregion viewer-host

# region cache-policy
# Every query parameter changes the image (time, render, rescale, ...); TTLs
# follow the origin's Cache-Control (long for pinned times, 60 s for "latest").
resource "aws_cloudfront_cache_policy" "titiler" {
  name        = "${var.name}-query-strings"
  min_ttl     = 0
  default_ttl = 3600
  max_ttl     = 31536000

  parameters_in_cache_key_and_forwarded_to_origin {
    enable_accept_encoding_gzip   = true
    enable_accept_encoding_brotli = true
    cookies_config {
      cookie_behavior = "none"
    }
    headers_config {
      # CORS responses vary by Origin unless any origin is allowed
      header_behavior = local.cors_any ? "none" : "whitelist"
      dynamic "headers" {
        for_each = local.cors_any ? [] : [1]
        content {
          items = ["Origin"]
        }
      }
    }
    query_strings_config {
      query_string_behavior = "all"
    }
  }
}

# A public API (cors_origins = ["*"]) has no Origin in the cache key, so a
# tile first cached for a request without Origin (curl, a script) would come
# back to browsers without CORS headers: CloudFront adds them to every
# response instead.
resource "aws_cloudfront_response_headers_policy" "public_cors" {
  count = local.cors_any ? 1 : 0
  name  = "${var.name}-public-cors"

  cors_config {
    access_control_allow_credentials = false
    origin_override                  = true
    access_control_max_age_sec       = 86400
    access_control_allow_origins {
      items = ["*"]
    }
    access_control_allow_methods {
      items = ["GET", "HEAD", "OPTIONS"]
    }
    access_control_allow_headers {
      items = ["*"]
    }
    access_control_expose_headers {
      items = ["x-ycgs-provider", "x-ycgs-datetime", "content-crs", "content-bbox", "content-datetime",
      "content-profile", "content-disposition", "link", "etag"]
    }
  }
}

data "aws_cloudfront_origin_request_policy" "all_viewer_except_host" {
  name = "Managed-AllViewerExceptHostHeader"
}
# endregion cache-policy

# Every product of a dataset prefix must live in one deployment, and no noaa
# product may share a prefix with another deployment's (the routes above).
resource "terraform_data" "ogc_routes_check" {
  count = var.ogc ? 1 : 0
  lifecycle {
    precondition {
      condition = alltrue([for d, deps in local.ogc_datasets : length(distinct(deps)) == 1]) && alltrue([
        for id, p in local.products : p.deployment != "noaa" || !anytrue([for d in keys(local.ogc_datasets) : startswith(id, "${d}-")])
      ]) && alltrue([for id, p in local.products : startswith(id, "${p.dataset}-")])
      error_message = "products.yaml: product ids must start with their dataset, and a dataset prefix must map to one deployment."
    }
  }
}

resource "aws_cloudfront_distribution" "this" {
  #checkov:skip=CKV_AWS_305:API, not a website; / returns the landing JSON
  #checkov:skip=CKV_AWS_68:No WAF; API Gateway throttling and Lambda concurrency limits bound cost
  #checkov:skip=CKV_AWS_86:Access logging not enabled (API Gateway access logs per region)
  #checkov:skip=CKV_AWS_174:Default CloudFront certificate (no custom domain yet)
  #checkov:skip=CKV_AWS_310:No origin failover; each dataset has one home region
  #checkov:skip=CKV_AWS_374:No geo restriction
  #checkov:skip=CKV2_AWS_32:Response headers come from titiler (CORS, Cache-Control)
  #checkov:skip=CKV2_AWS_42:Default CloudFront certificate (no custom domain yet)
  #checkov:skip=CKV2_AWS_47:No WAF
  enabled         = true
  comment         = var.name # YCGS titiler (multi-region)
  is_ipv6_enabled = true
  http_version    = "http2and3"
  price_class     = var.price_class

  # region origins
  dynamic "origin" {
    for_each = local.origins
    content {
      origin_id   = origin.key
      domain_name = origin.value

      custom_origin_config {
        http_port              = 80
        https_port             = 443
        origin_protocol_policy = "https-only"
        origin_ssl_protocols   = ["TLSv1.2"]
        origin_read_timeout    = 30
      }

      custom_header {
        name  = "X-Origin-Verify"
        value = random_password.origin_verify.result
      }

      # One shared cache in front of the origin: edge locations fill from it
      # rather than each asking the tiler to render the tile again.
      dynamic "origin_shield" {
        for_each = var.origin_shield ? [1] : []
        content {
          enabled              = true
          origin_shield_region = local.shield_regions[origin.key]
        }
      }
    }
  }
  # endregion origins

  # region behaviors
  default_cache_behavior {
    target_origin_id           = "noaa"
    viewer_protocol_policy     = "redirect-to-https"
    allowed_methods            = ["GET", "HEAD", "OPTIONS"]
    cached_methods             = ["GET", "HEAD"]
    compress                   = true
    cache_policy_id            = aws_cloudfront_cache_policy.titiler.id
    origin_request_policy_id   = data.aws_cloudfront_origin_request_policy.all_viewer_except_host.id
    response_headers_policy_id = local.cors_any ? aws_cloudfront_response_headers_policy.public_cors[0].id : null

    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.viewer_host.arn
    }
  }

  dynamic "ordered_cache_behavior" {
    for_each = local.routes
    content {
      path_pattern               = ordered_cache_behavior.value.path
      target_origin_id           = ordered_cache_behavior.value.origin
      viewer_protocol_policy     = "redirect-to-https"
      allowed_methods            = ["GET", "HEAD", "OPTIONS"]
      cached_methods             = ["GET", "HEAD"]
      compress                   = true
      cache_policy_id            = aws_cloudfront_cache_policy.titiler.id
      origin_request_policy_id   = data.aws_cloudfront_origin_request_policy.all_viewer_except_host.id
      response_headers_policy_id = local.cors_any ? aws_cloudfront_response_headers_policy.public_cors[0].id : null

      function_association {
        event_type   = "viewer-request"
        function_arn = aws_cloudfront_function.viewer_host.arn
      }
    }
  }
  # endregion behaviors

  # region error-caching
  # Don't cache errors from the origin (e.g. a cold, timed-out tile).
  dynamic "custom_error_response" {
    for_each = [500, 502, 503, 504]
    content {
      error_code            = custom_error_response.value
      error_caching_min_ttl = 0
    }
  }
  # endregion error-caching

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    cloudfront_default_certificate = true
  }
}
