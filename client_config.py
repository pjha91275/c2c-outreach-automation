"""Client candidate profiles, C2C target role mappings, exclusion filters, and email templates."""

from __future__ import annotations

import os
from typing import Any

# Default search exclusions combining PDF spec + C2C Internship task requirements:
# Java Developer C2C -Bench -Sales -W2 -Full-Time -Hotlist
DEFAULT_C2C_EXCLUSIONS: list[str] = [
    "Bench",
    "Sales",
    "W2",
    "Full-Time",
    "Hotlist",
    "fulltime",
    "available consultants",
]

CANDIDATE_ROLES: dict[str, dict[str, Any]] = {
    "safi": {
        "primary_role": "Java Developer",
        "search_roles": [
            "Java Developer",
            "Senior Java Developer",
            "Java Microservices Developer",
        ],
        "exclusion_keywords": list(DEFAULT_C2C_EXCLUSIONS),
        "allowed_domains": [
            "java",
            "j2ee",
            "spring",
            "backend",
            "software",
            "full stack",
            "fullstack",
            "microservices",
            "api",
        ],
    },
    "tanuja": {
        "primary_role": "Data Scientist",
        "search_roles": [
            "Data Scientist",
            "Machine Learning Engineer",
            "Senior Data Engineer",
        ],
        "exclusion_keywords": list(DEFAULT_C2C_EXCLUSIONS),
        "allowed_domains": [
            "data",
            "machine learning",
            "ml",
            "ai",
            "python",
            "analytics",
            "scientist",
        ],
    },
    "jane_doe": {
        "primary_role": "React Developer",
        "search_roles": [
            "React Developer",
            "Frontend Engineer",
            "UI Developer",
        ],
        "exclusion_keywords": list(DEFAULT_C2C_EXCLUSIONS),
        "allowed_domains": [
            "react",
            "frontend",
            "front-end",
            "ui",
            "javascript",
            "typescript",
            "next.js",
        ],
    },
}

CLIENTS: dict[str, dict[str, Any]] = {
    "safi": {
        "name": "Safi Mohammed",
        "email": "safi.mohammed.dev@example.com",
        "phone": "469-555-0142",
        "linkedin": "https://www.linkedin.com/in/safi-mohammed-java",
        "location": "Dallas, TX",
        "relocation": "Open to Relocate (Remote / Hybrid / Onsite)",
        "work_auth": "H1B (C2C)",
        "availability": "Immediate",
        "experience": "8+ Years",
        "resume_candidates": [
            "clients/safi_java_resume.docx",
            "clients/safi_java_resume.pdf",
        ],
        "customizer": "safi",
    },
    "tanuja": {
        "name": "Tanuja Reddy",
        "email": "tanuja.reddy.ds@example.com",
        "phone": "408-555-0198",
        "linkedin": "https://www.linkedin.com/in/tanuja-reddy-ds",
        "location": "San Jose, CA",
        "relocation": "Yes",
        "work_auth": "GC-EAD (C2C)",
        "availability": "Immediate",
        "experience": "6+ Years",
        "resume_candidates": [
            "clients/tanuja_ds_resume.docx",
            "clients/tanuja_ds_resume.pdf",
        ],
        "customizer": "tanuja",
    },
    "jane_doe": {
        "name": "Jane Doe",
        "email": "janedoe@example.com",
        "phone": "555-019-2834",
        "linkedin": "https://www.linkedin.com/in/janedoe",
        "location": "Dallas, TX",
        "relocation": "Yes",
        "work_auth": "H1B",
        "availability": "Immediate",
        "experience": "5+ Years",
        "resume_candidates": [
            "clients/jane_doe_resume.docx",
        ],
        "customizer": "default",
    },
}

# 65+ technology keywords for JD scanning & dynamic email hooking
JD_KEYWORDS: list[str] = [
    "Java",
    "Java 17",
    "Java 11",
    "Java 8",
    "Spring Boot",
    "Spring Cloud",
    "Spring Security",
    "Spring MVC",
    "Hibernate",
    "JPA",
    "Microservices",
    "REST API",
    "GraphQL",
    "Kafka",
    "RabbitMQ",
    "AWS",
    "EC2",
    "EKS",
    "ECS",
    "Lambda",
    "S3",
    "Azure",
    "GCP",
    "Kubernetes",
    "Docker",
    "Terraform",
    "Jenkins",
    "CI/CD",
    "GitHub Actions",
    "PostgreSQL",
    "MySQL",
    "Oracle",
    "MongoDB",
    "Redis",
    "DynamoDB",
    "Cassandra",
    "Elasticsearch",
    "Python",
    "PyTorch",
    "TensorFlow",
    "Scikit-Learn",
    "Pandas",
    "Spark",
    "PySpark",
    "Snowflake",
    "Databricks",
    "Airflow",
    "SQL",
    "React",
    "Angular",
    "TypeScript",
    "JavaScript",
    "Node.js",
    "Next.js",
    "Redux",
    "HTML5",
    "CSS3",
    "Tailwind CSS",
    "JUnit",
    "Mockito",
    "Maven",
    "Gradle",
    "Git",
    "OAuth2",
    "JWT",
    "gRPC",
    "Linux",
    "Agile",
]

NON_USA_INDICATORS: list[str] = [
    "india",
    "pune",
    "noida",
    "hyderabad",
    "bangalore",
    "bengaluru",
    "chennai",
    "mumbai",
    "gurgaon",
    "gurugram",
    "delhi",
    "kolkata",
    "ahmedabad",
    "canada",
    "toronto",
    "vancouver",
    "montreal",
    "calgary",
    "ottawa",
    "uk",
    "united kingdom",
    "london",
    "manchester",
    "dubai",
    "uae",
    "singapore",
    "australia",
    "sydney",
    "melbourne",
    "germany",
    "berlin",
    "mexico",
    "philippines",
    "manila",
    "europe",
    "latam",
    "ist ",
    "gmt",
    "cet",
]

USA_INDICATORS: list[str] = [
    "usa",
    "u.s.",
    "u.s.a",
    "united states",
    "us only",
    "us-based",
    "us based",
    "remote us",
    "us remote",
    "onsite us",
    "est",
    "cst",
    "mst",
    "pst",
    "h1b",
    "gc",
    "usc",
    "green card",
    "us citizen",
    "ead",
    "dallas",
    "austin",
    "houston",
    "chicago",
    "new york",
    "nyc",
    "atlanta",
    "charlotte",
    "seattle",
    "san jose",
    "san francisco",
    "boston",
    "phoenix",
    "denver",
    "tampa",
    "miami",
    "irving",
    "plano",
    "alpharetta",
    "jersey city",
    "raleigh",
    "columbus",
    "minneapolis",
    "detroit",
    "philadelphia",
    "washington dc",
    "reston",
    "mclean",
    "herndon",
    "california",
    "texas",
    "florida",
    "virginia",
    "new jersey",
    "illinois",
    "georgia",
    "north carolina",
    "massachusetts",
    "washington",
    "arizona",
    "colorado",
    "ohio",
    "pennsylvania",
]

US_STATE_CODES: set[str] = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
    "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
    "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
    "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC",
}

BENCH_EXCLUSION_PHRASES: list[str] = [
    "on my bench",
    "on our bench",
    "available on bench",
    "bench sales",
    "hotlist",
    "hot list",
    "candidate available",
    "consultants available",
    "available consultants",
    "marketing my consultant",
    "marketing our consultant",
    "looking for c2c roles for my",
    "please share requirements for my",
    "daily hotlist",
    "bench list",
    "w2 only",
    "no c2c",
    "no corp to corp",
    "no corp-to-corp",
    "full-time only",
    "fulltime only",
    "direct hire only",
    "w2/ft",
]

# Mismatched engineering domain keywords when evaluating job title lines
DOMAIN_MISMATCH_TERMS: dict[str, list[str]] = {
    "java": [
        "qa", "quality assurance", "sdet", "salesforce", "sap ", "servicenow",
        "workday", "peoplesoft", "oracle apps", "scrum master", "project manager",
        "business analyst", "mainframe", "cobol", "network engineer", "helpdesk",
        "devops only", "site reliability", "sre ", ".net", "c#", "ios developer",
        "android developer", "power bi", "tableau", "informatica", "mulesoft",
    ],
    "data": [
        "qa", "salesforce", "sap ", "servicenow", "workday", "mainframe",
        "network engineer", "helpdesk", "scrum master", "frontend", "react developer",
        "angular developer", "ios developer", "android developer",
    ],
    "react": [
        "qa", "salesforce", "sap ", "servicenow", "workday", "mainframe",
        "cobol", "network engineer", "data scientist", "dba", "oracle apps",
    ],
}

EMAIL_TEMPLATE = """Hi {recruiter_greeting},

I hope you are doing well! I came across your LinkedIn requirement for the {role} position and would like to submit my profile for your C2C consideration.

{dynamic_hook}

Here is a quick snapshot of my profile:
- Candidate Name : {candidate_name}
- Role           : {role}
- Experience     : {experience}
- Current Location: {location}
- Relocation     : {relocation}
- Work Auth      : {work_auth}
- Availability   : {availability}
- Phone          : {phone}
- Email          : {candidate_email}
- LinkedIn       : {linkedin}

I have attached my tailored resume for your review. Please let me know a convenient time to connect and discuss this opportunity further.

Best regards,
{candidate_name}
{phone} | {candidate_email}
{linkedin}
"""

FOLLOWUP_TEMPLATE = """Hi {recruiter_greeting},

I wanted to briefly follow up on my earlier email regarding the {role} C2C opportunity.

{value_proposition}

I am immediately available ({work_auth}, {experience} experience) and have re-attached my resume for quick reference. Would you be open to a brief call this week?

Best regards,
{candidate_name}
{phone} | {candidate_email}
{linkedin}
"""


def get_team_lead_email() -> str:
    return os.getenv("TEAM_LEAD_EMAIL", "").strip()


def get_admin_email() -> str:
    return os.getenv("ADMIN_EMAIL", "").strip()
