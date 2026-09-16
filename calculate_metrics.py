import os
from openai import OpenAI
import json

OPENAI_API_KEY="sk-shrmaawtxeuzmokrshcmbttxatxbhcsglucrztjmpbqmh"
OPENAI_BASE_URL="https://taotoken.net/api/v1"

def prepare_gt(gt_file):
    index=0
    with open(gt_file, 'r', encoding='utf-8') as f:
        gt = json.load(f)
    map_gt = {}
    type_mapping={
        "Unexpected Task Result": "UTR",
        "Operation Not Response": "ONR",
        "Navigation Logic Error": "NLE",
    }
    for item in gt:
        instructions = item['instructions']
        end=index+len(instructions['defects_oriented'])+len(instructions['exploration_oriented'])
        for i in range(index, end):
            map_gt[i]={
            "defect_type": type_mapping.get(item['defect_type'], item['defect_type']),
            "defect_desc": item['defect_desc']
        }
        index = end
    return map_gt


def prepare_pred(pred_path):
    bugs=[]
    for file in os.listdir(pred_path):
        if file.endswith('.json'):
            with open(os.path.join(pred_path, file), 'r', encoding='utf-8') as f:
                pred = json.load(f)
            for item in pred:
                if item.get('types',"") == "BugDetector":
                    if len(bugs)>0:
                        bugs.pop()
                    content=item["action"]
                    bug=content["actions"][0]["text"]
                    bug_type=bug[:3]
                    bugs.append({
                        "execute_action": content["raw_action"],
                        "bug_type": bug_type,
                        "bug_desc": bug
                    })
    return bugs

def call_llm(pred, gt, api_key, base_url, model="gpt-5.4"):

    client = OpenAI(api_key=api_key, base_url=base_url)

    system_prompt = """You are a bug matching judge. Compare the PREDICTED bug description against the GROUND TRUTH bug description.

Output "is_matched: true" if the bug DESCRIPTION points to the same underlying issue (same component, same failure behavior).
Output "is_matched: false" if the descriptions describe clearly different issues."""

    output_format = """
    ```json
    {
        "is_matched": "boolean indicating if the predicted bug matches the ground truth bug"
    }
    ```"""
    user_prompt = f"""
=== GROUND TRUTH BUG ===
Bug Type: {gt['defect_type']}
Bug Description: {gt['defect_desc']}

=== PREDICTED BUG ===
Bug Type: {pred['bug_type']}
Bug Description: {pred['bug_desc']}

JSON Output Format: {output_format}
Determine if they match. Output JSON with a single field "is_matched".
"""

    response = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ],
        temperature=0,
        max_tokens=50,
        response_format={"type": "json_object"}
    )

    try:
        result = json.loads(response.choices[0].message.content)
        return result.get("is_matched", False)
    except (json.JSONDecodeError, KeyError, AttributeError):
        return False


def calculate_metrics(results_path, gt_file):
    TP = 0
    FP = 0
    total_gt = 0
    map_gt = prepare_gt(gt_file)
    index = 0
    for pred_folder in sorted(os.listdir(results_path), key=lambda f: os.path.getmtime(os.path.join(results_path, f))):
        pred_path = os.path.join(results_path, pred_folder)
        if os.path.isdir(pred_path):
            bugs = prepare_pred(pred_path)
            gt_info=map_gt.get(index, {})
            total_gt += 1
            for bug in bugs:
                is_matched = call_llm(
                    pred=bug,
                    gt=gt_info,
                    api_key=OPENAI_API_KEY,
                    base_url=OPENAI_BASE_URL
                )
                if is_matched:
                    TP += 1
                else:
                    FP += 1
                print(f"Predicted Bug: {bug['bug_desc']}")
                print(f"Ground Truth Bug: {gt_info['defect_desc']}")
                print(f"Match Result: {is_matched}")
                print("-" * 50)
            index+=1
            if index%10==0:
                print(f"Processed {index} tasks...")
                tmp_prec = TP / (TP + FP) if (TP + FP) > 0 else 0
                tmp_recall = TP / total_gt if total_gt > 0 else 0
                tmp_f1 = 2 * tmp_prec * tmp_recall / (tmp_prec + tmp_recall) if (tmp_prec + tmp_recall) > 0 else 0
                print(f"Current Precision: {tmp_prec:.4f}, Current Recall: {tmp_recall:.4f}", f"Current F1 Score: {tmp_f1:.4f}")
    
    # Calculate final metrics
    precision = TP / (TP + FP) if (TP + FP) > 0 else 0
    recall = TP / total_gt if total_gt > 0 else 0
    f1_score = 2 * precision * recall / (precision + recall) if (precision + recall) > 0 else 0
    print(f"Final Precision: {precision:.4f}, Final Recall: {recall:.4f}, Final F1 Score: {f1_score:.4f}")
    with open(os.path.join(results_path, "metrics_1.json"), 'w') as f:
        json.dump({
            "precision": precision,
            "recall": recall,
            "f1_score": f1_score
        }, f)
    
    print("Metrics calculation completed. Results saved to metrics.json.")


if __name__ == "__main__":
    results_path = "./experiments-guitester"
    gt_file = "GUITestBench/gui_test_bench.json"
    calculate_metrics(results_path, gt_file)
