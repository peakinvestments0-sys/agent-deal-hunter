from typing import Dict, Any

def calculate_buy_box(listing_price: float, estimated_value: float, sqft: int = 1500, year_built: int = 1980, condition: str = "average") -> Dict[str, Any]:
    """
    Computes investor acquisition metrics based on the transcript's 50-60% rule:
    - Conservative ARV / AVM
    - Estimated Rehab Budget based on sqft, age, and condition
    - 15% investor margin
    - Target Cash Offer Range (50% - 62% of ARV)
    - Max Allowable Offer (MAO)
    """
    arv = estimated_value if estimated_value > 0 else (listing_price if listing_price > 0 else 300000.0)
    
    # Rehab multiplier estimate
    current_year = 2026
    age = max(0, current_year - (year_built if year_built > 1900 else 1980))
    
    if condition.lower() in ["gut", "heavy", "poor", "original"]:
        rehab_per_sqft = 45.0 + (0.15 * age)
    elif condition.lower() in ["light", "cosmetic", "good"]:
        rehab_per_sqft = 20.0 + (0.05 * age)
    else:  # Average / Unknown
        rehab_per_sqft = 32.0 + (0.10 * age)
        
    sqft_clean = sqft if sqft and sqft > 400 else 1500
    est_rehab = round(sqft_clean * rehab_per_sqft, -2)
    
    # 15% target investor margin
    margin_15 = round(arv * 0.15, -2)
    
    # Target cash range (50% to 62% rule)
    target_low = round(arv * 0.50, -2)
    target_high = round(arv * 0.62, -2)
    
    # Formula-based MAO: ARV * 0.70 - Rehab
    formula_mao = round(max(0, (arv * 0.70) - est_rehab), -2)
    
    return {
        "arv": arv,
        "est_rehab": est_rehab,
        "rehab_per_sqft": round(rehab_per_sqft, 2),
        "target_low": target_low,
        "target_high": target_high,
        "formula_mao": formula_mao,
        "margin_15": margin_15
    }

def generate_setup_call_hud(agent_name: str, property_address: str, asking_price: float,
                            buy_box: Dict[str, Any], condition_notes: str = "",
                            occupancy: str = "Vacant", timeline: str = "ASAP",
                            has_financial_inputs: bool = True) -> Dict[str, Any]:
    """Short, optional prompts for an MLS introduction and a future agent connection.

    Retain the existing calculator and API shape; no agent estimate feeds underwriting.
    """
    import math

    first_name = agent_name.strip().split()[0] if agent_name and agent_name.strip() else "there"
    street = property_address.split(",")[0].strip() if property_address else "[Street Name]"
    offer = buy_box.get("formula_mao")
    valid_offer = has_financial_inputs and isinstance(offer, (int, float)) and math.isfinite(offer) and offer > 0
    offer_script = (
        "Well, looking at what it needs, I'd probably have to be somewhere around "
        "{offer}. Is that even something worth talking about?"
    )
    transition = (
        "Yeah, I think we're probably going to be too far apart on that one. Let me ask you something. "
        "Do you ever come across properties that need work before they hit the market?"
    )
    steps = [
        {
            "step_num": 1, "title": "Connect",
            "script": f"Hey {first_name}, this is John. I'm an investor here in Orlando. I was looking at your listing over on {street} and wanted to ask you a couple things about it.",
            "question": "What's the story on that property?",
        },
        {
            "step_num": 2, "title": "Property & Seller",
            "question": "What can you tell me about the property that I wouldn't find online?",
            "prompt_groups": [
                {"title": "Property condition", "questions": [
                    "What kind of work does it need?", "How old are the roof and AC?",
                    "Has the plumbing or electrical been updated?", "Anything major I should know about?",
                ]},
                {"title": "Seller situation", "questions": [
                    "Is anybody living there now?", "What's got them looking to sell?",
                    "Are they trying to sell pretty quickly, or are they in no hurry?",
                    "Have they had any offers yet?", "What happened with those offers?",
                ]},
            ],
        },
        {
            "step_num": 3, "title": "Numbers",
            "question": "You're familiar with that area. What do you think that house would sell for completely fixed up?",
            "follow_ups": ["And what do you think it would take to get it there?", "How flexible do you think the seller is on the asking price?"],
        },
        {"step_num": 4, "title": "Is There a Deal?"},
        {
            "step_num": 5, "title": "Agent Connection",
            "question": "Do you ever come across properties that need work before they hit the market?",
            "yes": [
                "That's really what I'm looking for. Houses that need some work where the seller just wants to sell as-is.",
                "How often do you run into something like that?",
                "If you come across something like that, I'd definitely be interested in taking a look.",
            ],
            "representation": "And if you bring me something that works, I'm happy to talk about having you represent me on the purchase.",
            "no": "Gotcha. Well, if you do run across anything like that down the road, I'd love to take a look.",
            "closing": "Mind if I check in with you from time to time?",
        },
    ]
    return {
        "agent_name": agent_name, "property_address": property_address,
        "target_range": f"${buy_box['target_low']:,.0f} - ${buy_box['target_high']:,.0f}",
        "steps": steps, "offer_amount": offer if valid_offer else None,
        "offer_script_template": offer_script, "transition": transition,
        "offer_responses": [
            {"label": "That's too low.", "script": "Yeah, I figured we might be pretty far apart. Where do you think we'd need to be to have a shot?"},
            {"label": "How did you get that number?", "script": "I'm using 70% of the fixed-up value, less repairs, to leave room for closing costs, commissions, and profit."},
            {"label": "Seller might consider it.", "script": "Alright, let me put the offer together and send it over."},
            {"label": "Seller won't consider it.", "script": "Yeah, I understand. Sounds like we're probably too far apart on that one."},
        ],
    }
