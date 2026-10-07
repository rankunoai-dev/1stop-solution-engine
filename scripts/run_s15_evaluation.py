#!/usr/bin/env python3
"""S-15 Golden-Set Evaluation Runner.

Automates the golden-set evaluation protocol from docs/investigation/S15_GOLDEN_SET_EVAL.md
Collects citation accuracy, hallucination rate, latency, and token counts.

Usage:
    python scripts/run_s15_evaluation.py [--warm-up] [--golden-set PATH] [--output PATH]

Prerequisites:
    - Ollama running on http://localhost:11434
    - qwen2.5:32b-instruct-q4_k_m model pulled
    - .env configured with LLM_PROVIDER=ollama
"""

import asyncio
import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx

# Try importing from project; fall back gracefully
try:
    from src.integrations.llm.base import Message
    from src.integrations.llm.ollama_adapter import OllamaAdapter
except ImportError:
    print("⚠️  Could not import 1Stop modules. Using direct Ollama integration.")
    OllamaAdapter = None
    Message = None


@dataclass
class EvaluationResult:
    """One tool evaluation result."""

    tool_id: str
    tool_name: str
    query: str
    response: str
    latency_sec: float
    input_tokens: int
    output_tokens: int
    cost_usd: float
    citation_accuracy: float = 0.0  # 1-10 scale, filled manually
    hallucination_rate: float = 0.0  # 0-10 scale, filled manually


class OllamaEvaluator:
    """S-15 evaluation runner using Ollama."""

    def __init__(self, base_url: str = "http://localhost:11434", model: str = None):
        self.base_url = base_url
        self.model = model or "qwen2.5:32b-instruct-q4_k_m"
        self.client = httpx.AsyncClient(timeout=60.0)

    async def verify_endpoint(self) -> bool:
        """Check if Ollama is reachable and model exists."""
        try:
            resp = await self.client.get(f"{self.base_url}/api/tags")
            resp.raise_for_status()
            tags = resp.json()
            models = [m["name"] for m in tags.get("models", [])]

            if self.model in models:
                print("✓ Ollama endpoint reachable")
                print(f"✓ Model '{self.model}' is loaded")
                return True
            print(f"✗ Model '{self.model}' not found")
            print(f"  Available models: {models}")
            return False
        except Exception as e:
            print(f"✗ Cannot reach Ollama at {self.base_url}")
            print(f"  Error: {e}")
            return False

    async def measure_warm_up(self) -> dict:
        """Phase 1: Measure cold-start vs warm latency."""
        print("\n=== PHASE 1: WARM-UP ===")
        print("Measuring model load time and subsequent latency...")

        results = {}

        # Cold start: first call after model init
        start = time.perf_counter()
        try:
            resp = await self.client.post(
                f"{self.base_url}/api/chat",
                json={
                    "model": self.model,
                    "messages": [{"role": "user", "content": "Hello"}],
                    "stream": False,
                },
            )
            resp.raise_for_status()
            cold_start = time.perf_counter() - start
            results["cold_start_sec"] = cold_start
            print(f"  Cold-start latency: {cold_start:.2f}s")
        except Exception as e:
            print(f"  ✗ Cold-start failed: {e}")
            return results

        # Warm: second call (model already in VRAM)
        await asyncio.sleep(0.5)
        start = time.perf_counter()
        try:
            resp = await self.client.post(
                f"{self.base_url}/api/chat",
                json={
                    "model": self.model,
                    "messages": [{"role": "user", "content": "World"}],
                    "stream": False,
                },
            )
            resp.raise_for_status()
            warm = time.perf_counter() - start
            results["warm_latency_sec"] = warm
            print(f"  Warm latency: {warm:.2f}s")
        except Exception as e:
            print(f"  ✗ Warm latency failed: {e}")

        return results

    async def evaluate_tool(self, tool_id: str, tool_name: str, readme: str) -> EvaluationResult:
        """Evaluate one tool via Ollama."""
        query = f"What is the {tool_name} tool and what does it do?"

        # Construct system + user messages
        system_msg = "You are a helpful assistant. Answer based only on the provided README."
        user_msg = f"README:\n{readme}\n\nQ: {query}"

        start = time.perf_counter()
        try:
            resp = await self.client.post(
                f"{self.base_url}/api/chat",
                json={
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": system_msg},
                        {"role": "user", "content": user_msg},
                    ],
                    "stream": True,
                },
            )
            resp.raise_for_status()

            full_response = ""
            input_tokens = 0
            output_tokens = 0

            async for line in resp.aiter_lines():
                if not line:
                    continue
                try:
                    chunk = json.loads(line)
                    if "message" in chunk and "content" in chunk["message"]:
                        full_response += chunk["message"]["content"]
                    if chunk.get("done"):
                        input_tokens = chunk.get("prompt_eval_count", 0)
                        output_tokens = chunk.get("eval_count", 0)
                except json.JSONDecodeError:
                    pass

            elapsed = time.perf_counter() - start

            return EvaluationResult(
                tool_id=tool_id,
                tool_name=tool_name,
                query=query,
                response=full_response,
                latency_sec=elapsed,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost_usd=0.0,  # Ollama is free
            )

        except Exception as e:
            print(f"  ✗ Evaluation failed for {tool_name}: {e}")
            return EvaluationResult(
                tool_id=tool_id,
                tool_name=tool_name,
                query=query,
                response=f"ERROR: {str(e)}",
                latency_sec=time.perf_counter() - start,
                input_tokens=0,
                output_tokens=0,
                cost_usd=0.0,
            )

    async def run_golden_set(self, tools: list[dict]) -> list[EvaluationResult]:
        """Phase 3: Evaluate golden-set tools."""
        print("\n=== PHASE 3: GOLDEN-SET EVALUATION ===")
        print(f"Evaluating {len(tools)} tools...\n")

        results = []
        for i, tool in enumerate(tools, 1):
            print(f"[{i}/{len(tools)}] Evaluating {tool['name']}...", end=" ", flush=True)
            result = await self.evaluate_tool(tool["id"], tool["name"], tool["readme"])
            results.append(result)
            print(f"✓ {result.latency_sec:.2f}s")

        return results


def create_golden_set_fixtures() -> list[dict]:
    """Create 20 synthetic tool descriptions for evaluation."""
    return [
        {
            "id": "tool-001",
            "name": "RankUno Analytics",
            "readme": """# RankUno Analytics

A comprehensive analytics platform for tracking SEO performance and search visibility.

## Features
- Real-time ranking tracking across 100+ search engines
- Competitor analysis and benchmarking
- Historical trend analysis with 5-year data retention
- Custom report generation and scheduling
- API access for programmatic data retrieval

## Usage
```
POST /api/v1/rankings
{"domain": "example.com", "keywords": ["seo", "analytics"]}
```

## Pricing
- Starter: $99/month
- Professional: $299/month
- Enterprise: Custom pricing

## Support
Email support available 9am-5pm EST.""",
        },
        {
            "id": "tool-002",
            "name": "Content Optimizer",
            "readme": """# Content Optimizer

Optimize your content for search engines and user engagement.

## Key Capabilities
- SEO score calculation
- Readability analysis
- Keyword density optimization
- Meta tag suggestions
- Internal linking recommendations

## API
```python
from content_optimizer import analyze
result = analyze(text="your content here")
print(result.seo_score)  # 0-100
```

## Requirements
- Python 3.8+
- 512MB RAM minimum""",
        },
        {
            "id": "tool-003",
            "name": "Link Manager",
            "readme": """# Link Manager

Manage internal and external links at scale.

## Functions
1. Link auditing - detect broken links, redirects
2. Link scheduling - bulk update link targets
3. Link analytics - track clicks and conversions
4. Anchor text optimization

## Configuration
```json
{
  "check_frequency": "daily",
  "redirect_timeout": 5000,
  "report_email": "admin@example.com"
}
```""",
        },
        {
            "id": "tool-004",
            "name": "Keyword Research",
            "readme": """# Keyword Research Tool

Discover high-value keywords for your SEO strategy.

Research features:
- Monthly search volume trends
- Keyword difficulty scoring
- SERP competitor analysis
- Long-tail keyword suggestions
- Search intent classification

Data Sources: Google Trends, Semrush API, Ahrefs

CLI Usage:
```bash
keyword-research --domain example.com --depth 3
```""",
        },
        {
            "id": "tool-005",
            "name": "Technical Auditor",
            "readme": """# Technical Auditor

Comprehensive technical SEO auditing tool.

Audit Categories:
- Site structure and crawlability
- Mobile responsiveness
- Core Web Vitals
- Schema markup validation
- Structured data errors
- Robots.txt and sitemap analysis

Docker deployment:
```
docker run -e SITE_URL=https://example.com rankuno/auditor
```""",
        },
        {
            "id": "tool-006",
            "name": "Backlink Analyzer",
            "readme": """# Backlink Analyzer

Analyze your backlink profile and domain authority.

Services:
- Link discovery and classification
- Anchor text analysis
- referring domain metrics
- Competitor backlink research
- Link velocity tracking
- Disavow file management

Integration:
```bash
curl -X GET https://api.backlink-analyzer.io/v2/links \
  -H "Authorization: Bearer YOUR_TOKEN"
```""",
        },
        {
            "id": "tool-007",
            "name": "SERP Monitor",
            "readme": """# SERP Monitor

Track search engine result page changes in real-time.

Monitoring capabilities:
- Position tracking updates
- New competitor detection
- Featured snippet monitoring
- Local pack changes
- Knowledge panel updates
- Algorithm change detection

Webhook support for instant notifications.""",
        },
        {
            "id": "tool-008",
            "name": "Content Calendar",
            "readme": """# Content Calendar

Plan and schedule content across multiple channels.

Features:
- Drag-and-drop calendar interface
- Multi-channel publishing (blog, social, email)
- Collaboration tools with role-based access
- Content templates library
- Performance analytics integration
- AI-powered content recommendations

Supported integrations: WordPress, Medium, LinkedIn, Twitter""",
        },
        {
            "id": "tool-009",
            "name": "Performance Dashboard",
            "readme": """# Performance Dashboard

Real-time visibility into your digital presence metrics.

Dashboards include:
- Traffic trends and sources
- Conversion funnel analysis
- User behavior heatmaps
- Page load performance metrics
- Revenue attribution
- ROI tracking by channel

Export formats: PDF, CSV, Excel
Scheduled reports: Daily, Weekly, Monthly""",
        },
        {
            "id": "tool-010",
            "name": "Local SEO Manager",
            "readme": """# Local SEO Manager

Optimize your presence in local search results.

Functionality:
- Google My Business automation
- Local citation building
- Review management and responses
- Local keyword targeting
- Map pack optimization
- Multi-location management

Best for: Service areas, franchises, retail locations""",
        },
        {
            "id": "tool-011",
            "name": "E-Commerce Optimizer",
            "readme": """# E-Commerce Optimizer

Maximize your online store's search visibility and conversions.

Optimization areas:
- Product page SEO
- Category optimization
- Schema markup for products
- Review and rating management
- Conversion rate optimization
- A/B testing framework

Supported platforms: Shopify, WooCommerce, BigCommerce, Custom""",
        },
        {
            "id": "tool-012",
            "name": "Video SEO Suite",
            "readme": """# Video SEO Suite

Optimize video content for search and discovery.

Services:
- Video sitemap generation
- Transcript optimization
- Thumbnail recommendations
- YouTube SEO optimization
- Video schema markup
- Search visibility tracking

Works with: YouTube, Vimeo, custom video players""",
        },
        {
            "id": "tool-013",
            "name": "PPC Manager",
            "readme": """# PPC Manager

Manage paid search campaigns across platforms.

Integrations:
- Google Ads
- Microsoft Ads
- Facebook Ads
- Amazon Ads
- LinkedIn Ads

Features:
- Bid management
- Budget allocation
- Keyword recommendations
- Quality score optimization
- Cross-platform reporting""",
        },
        {
            "id": "tool-014",
            "name": "Social Listener",
            "readme": """# Social Listener

Monitor brand mentions and industry conversations.

Capabilities:
- Real-time mention tracking
- Sentiment analysis
- Influencer identification
- Trend detection
- Competitor monitoring
- Crisis alert system

Data sources: Twitter, Reddit, News, Blogs, Forums

Webhook: Real-time updates to your systems""",
        },
        {
            "id": "tool-015",
            "name": "Email Campaign Suite",
            "readme": """# Email Campaign Suite

Design, send, and analyze email campaigns.

Tools included:
- Template builder with drag-and-drop
- Audience segmentation engine
- A/B testing platform
- Automation workflows
- Deliverability optimization
- Analytics and reporting

Integrations: CRM, e-commerce platforms, analytics tools""",
        },
        {
            "id": "tool-016",
            "name": "Data Studio",
            "readme": """# Data Studio

Create custom dashboards and reports from your data.

Features:
- Connect to 100+ data sources
- Real-time data visualization
- Custom metric calculations
- Scheduled report delivery
- Collaborative reports
- Mobile-responsive design

Export: PDF, email scheduling, embedded dashboards""",
        },
        {
            "id": "tool-017",
            "name": "CRM Integration Hub",
            "readme": """# CRM Integration Hub

Sync data between marketing and sales systems.

Supported CRMs:
- Salesforce
- HubSpot
- Pipedrive
- Zoho
- Microsoft Dynamics
- Custom APIs

Features:
- Two-way data sync
- Field mapping
- Conflict resolution
- Audit logs
- Rate limiting and error handling""",
        },
        {
            "id": "tool-018",
            "name": "Mobile App Analytics",
            "readme": """# Mobile App Analytics

Track user behavior in iOS and Android apps.

Metrics tracked:
- User acquisition and retention
- Event tracking
- Crash reporting
- Performance monitoring
- Custom funnel analysis
- Attribution modeling

SDKs: iOS (Swift), Android (Kotlin), React Native, Flutter""",
        },
        {
            "id": "tool-019",
            "name": "Voice Search Optimizer",
            "readme": """# Voice Search Optimizer

Optimize your content for voice-activated search.

Optimization focus:
- Conversational keyword targeting
- Question-based content structure
- Local voice search optimization
- Featured snippet positioning
- Natural language processing analysis
- Voice commerce integration

Supports: Google Assistant, Alexa, Siri queries""",
        },
        {
            "id": "tool-020",
            "name": "Attribution Model Builder",
            "readme": """# Attribution Model Builder

Build custom multi-touch attribution models.

Model types:
- First-touch, Last-touch, Linear
- Time-decay models
- Data-driven attribution
- Custom weightings
- Cross-device tracking

Integration: Google Analytics, Mixpanel, Amplitude, custom events

Export: CSV, JSON, API access for real-time model application""",
        },
    ]


async def main():
    """Run the full S-15 evaluation."""
    import sys

    # Parse args
    warm_up_only = "--warm-up" in sys.argv
    output_file = "docs/evaluation/s15_results.jsonl"

    # Create evaluator
    evaluator = OllamaEvaluator()

    # Verify endpoint
    print("Checking Ollama endpoint...\n")
    if not await evaluator.verify_endpoint():
        print(
            "\n❌ Ollama not ready. Install and start with:\n"
            "  ollama pull qwen2.5:32b-instruct-q4_k_m\n"
            "  ollama serve"
        )
        return

    # Phase 1: Warm-up
    warm_up_results = await evaluator.measure_warm_up()
    if not warm_up_results:
        print("❌ Warm-up failed. Check Ollama.")
        return

    if warm_up_only:
        print("✓ Warm-up complete. Ready for golden-set evaluation.")
        return

    # Phase 2: Golden-set selection
    print("\n=== PHASE 2: GOLDEN-SET SELECTION ===")
    golden_set = create_golden_set_fixtures()
    print(f"✓ Created {len(golden_set)} synthetic tool descriptions")

    # Phase 3: Evaluation
    results = await evaluator.run_golden_set(golden_set)

    # Phase 4: Analysis
    print("\n=== PHASE 4: DATA COLLECTION & ANALYSIS ===")
    latencies = [r.latency_sec for r in results]
    tokens_in = [r.input_tokens for r in results]
    tokens_out = [r.output_tokens for r in results]

    print("\nLatency Statistics:")
    print(f"  Mean: {sum(latencies) / len(latencies):.2f}s")
    print(f"  Min: {min(latencies):.2f}s")
    print(f"  Max: {max(latencies):.2f}s")
    print(f"  p99: {sorted(latencies)[-1]:.2f}s")

    print("\nToken Statistics:")
    print(f"  Input (mean): {sum(tokens_in) / len(tokens_in):.0f}")
    print(f"  Output (mean): {sum(tokens_out) / len(tokens_out):.0f}")

    # Save results
    Path(output_file).parent.mkdir(parents=True, exist_ok=True)
    with open(output_file, "w") as f:
        for result in results:
            f.write(json.dumps(asdict(result)) + "\n")
    print(f"\n✓ Results saved to {output_file}")

    print("\n=== EVALUATION READY FOR MANUAL REVIEW ===")
    print("Next steps:")
    print("1. Open docs/evaluation/s15_results.jsonl")
    print("2. For each result, manually rate:")
    print("   - Citation Accuracy (1-10): Are claims backed by README?")
    print("   - Hallucination Rate (0-10): Are there invented facts?")
    print("3. Fill S-15 evaluation report template:")
    print("   docs/investigation/S15_GOLDEN_SET_EVAL.md (Reporting Results section)")

    await evaluator.client.aclose()


if __name__ == "__main__":
    asyncio.run(main())
