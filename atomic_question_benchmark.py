"""Human-labeled regression examples of question form, not live model evaluation."""
import json
from concept_quality import compound_question

# Each label says whether a stem explicitly combines separate answer tasks.
# A single relation, condition or result can still be difficult.
CASES = [
    (True, "FIFO, OPT, LRU의 교체 기준을 각각 설명하고, 참조열 1,2,3,4,1,2,5,1,2,3,4,5에서 3프레임과 4프레임일 때의 폴트 횟수를 비교하시오."),
    (True, "가상 메모리의 원리를 설명하고 페이지 폴트 횟수를 계산하시오."),
    (True, "TCP Reno의 혼잡 제어를 설명하시오. slow start의 종료 조건은 무엇인가?"),
    (True, "질량과 가속도를 각각 구하시오."),
    (True, "민법상 최고에 따른 시효중단 요건을 설명하고 시효이익 포기의 효과를 서술하시오."),
    (True, "세포막 구성 물질과 리보솜 역할을 각각 설명하시오."),
    (True, "산화수를 계산한 후 반응물의 몰수를 구하시오."),
    (True, "지진파의 종류를 설명하고 진앙까지 거리를 계산하시오."),
    (True, "특허 출원 요건을 제시하고 상표의 등록 요건을 서술하시오."),
    (True, "함수의 반환형은 무엇인가? 인자 개수는 몇 개인가?"),
    (True, "배열의 주소를 구하고 스택 포인터 값을 계산하시오."),
    (True, "회로의 전압과 저항을 각각 계산하시오."),
    (False, "FIFO 페이지 교체에서 가장 먼저 들어온 페이지는 어떤 기준으로 선택되는가?"),
    (False, "초기 프레임이 비어 있고 프레임이 3개일 때 FIFO 참조열 1,2,3,1,4의 페이지 폴트 횟수를 구하시오."),
    (False, "LRU와 FIFO의 교체 대상 선택 기준은 어떻게 다른가?"),
    (False, "가상 메모리 사용 시 논리 주소 공간이 물리 메모리보다 클 수 있는가?"),
    (False, "저항력이 속력에 비례하는 낙하 운동에서 종단 속도에 도달할 때 알짜힘은 얼마인가?"),
    (False, "민법 제174조의 최고 이후 보완 조치에 요구되는 기간은 얼마인가?"),
    (False, "채무자 승인이 시효에 미치는 효과를 판단하는 기준을 설명하시오."),
    (False, "세포막에서 인지질의 소수성 꼬리는 어느 방향을 향하는가?"),
    (False, "농도가 같은 두 용액에서 온도가 높아질 때 반응 속도가 어떻게 변하는가?"),
    (False, "P파와 S파 중 액체를 통과할 수 있는 파동은 무엇인가?"),
    (False, "MIPS 식 평가 규약에서 계산 결과를 저장하는 레지스터는 무엇인가?"),
    (False, "전압이 6 V이고 저항이 3 Ω일 때 전류의 크기를 구하시오."),
    (False, "TCP 수신 윈도우가 0으로 광고되는 경우 송신자가 제약받는 동작은 무엇인가?"),
    (False, "두 청구항을 각각 검토한 결과 동일한 기술적 특징이 있을 때 공통 특징을 제시하시오."),
]

def benchmark():
    outcomes=[(label,compound_question(stem),stem) for label,stem in CASES]
    return {"examples":len(outcomes),"labeled_compound":sum(label for label,_,_ in outcomes),
            "compound_detected":sum(label and flag for label,flag,_ in outcomes),
            "single_target_preserved":sum(not label and not flag for label,flag,_ in outcomes),
            "mismatches":[{"question":stem,"expected_compound":label,"detected":flag}
                          for label,flag,stem in outcomes if label!=flag],
            "scope":"deterministic form screen only; model grounding and semantic judgment require evaluation on real documents"}

if __name__=="__main__":
    print(json.dumps(benchmark(),ensure_ascii=False,indent=2))
    raise SystemExit(bool(benchmark()["mismatches"]))
